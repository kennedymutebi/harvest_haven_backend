# Manual Local Walkthrough: Stage 1 Mobile Auth & Profile API (Admin-Issued Codes)

This guide runs the full `/api/mobile/` authentication and profile flow locally on **SQLite** using Windows PowerShell (no MySQL, no Redis, and no real SMS).

> **Member Auth Uses Admin-Issued Codes (No SMS)**
> Both **activation codes** (24-hour expiry) and **password reset codes** (2-hour expiry, env `ADMIN_RESET_CODE_EXPIRY_HOURS`) are issued in person by a SACCO admin, stored **hashed** in the database, audited in `AdminCodeAuditLog`, and returned **once** in the admin API response (never logged).
>
> `SMS_BACKEND=egosms` in production only controls the existing **deposit SMS notifications** (`SMSService.send_savings_notification`) and welcome SMS. Keep `SMS_BACKEND=fake` locally and on green.

---

## 1. Terminal 1 — Start Local SQLite Server

Run from the repository root (`C:\Users\USER\Desktop\harvest_haven_backend`):

```powershell
$py = "C:\Users\USER\venvs\harvest_haven\Scripts\python.exe"
$dbPath = Join-Path $env:TEMP "hh_manual_test.sqlite3"
$settingsFile = Join-Path $env:TEMP "local_sqlite_settings.py"

if (Test-Path $dbPath) { Remove-Item $dbPath -Force }

@"
from harvest_haven.settings_test import *
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': r'$dbPath',
    }
}
SMS_BACKEND = 'fake'
MOBILE_AUTH_ENABLED = True
"@ | Set-Content -Path $settingsFile -Encoding UTF8

$env:PYTHONPATH = $env:TEMP
$env:DJANGO_SETTINGS_MODULE = "local_sqlite_settings"
$env:SMS_BACKEND = "fake"

& $py manage.py migrate

& $py manage.py shell -c "from authentication.models import User; User.objects.create_superuser(username='localadmin', email='admin@local.test', password='AdminStrongPassword123!', first_name='Local', last_name='Admin', role='admin', is_admin_approved=True, is_active=True)"

& $py manage.py runserver 127.0.0.1:8000 --noreload
```

---

## 2. Terminal 2 — PowerShell API Helper

```powershell
$base = "http://127.0.0.1:8000"

function Invoke-Api {
    param(
        [string]$Method,
        [string]$Path,
        [hashtable]$Body = $null,
        [string]$Token = $null
    )
    $headers = @{ "Accept" = "application/json" }
    if ($Token) { $headers["Authorization"] = "Bearer $Token" }
    $params = @{
        Method          = $Method
        Uri             = "$base$Path"
        Headers         = $headers
        UseBasicParsing = $true
    }
    if ($Body -ne $null) {
        $params["ContentType"] = "application/json"
        $params["Body"] = ($Body | ConvertTo-Json -Depth 5)
    }
    try {
        $resp = Invoke-WebRequest @params
        $statusCode = [int]$resp.StatusCode
        $content = $resp.Content
    } catch {
        $webResp = $_.Exception.Response
        $statusCode = [int]$webResp.StatusCode
        $reader = New-Object System.IO.StreamReader($webResp.GetResponseStream())
        $content = $reader.ReadToEnd()
    }
    Write-Host "HTTP $statusCode  $Method $Path" -ForegroundColor Cyan
    Write-Host $content
    if ($content) { return ($content | ConvertFrom-Json) }
}
```

---

## 3. End-to-End Walkthrough

### Step 1: Admin login (`POST /api/auth/login/`)
- **Expected:** `HTTP 200` with `tokens.access` and `tokens.refresh`.

```powershell
$adminLogin = Invoke-Api POST "/api/auth/login/" @{
    email    = "admin@local.test"
    password = "AdminStrongPassword123!"
}
$adminToken = $adminLogin.tokens.access
```

### Step 2: Create a collector and a member via admin
- **Expected:** `POST /api/auth/collectors/` → `HTTP 201`; `POST /api/members/` → `HTTP 201`.

```powershell
$collector = Invoke-Api POST "/api/auth/collectors/" @{
    name         = "Central Collector"
    phone_number = "+256700999888"
} $adminToken

$member = Invoke-Api POST "/api/members/" @{
    first_name         = "Alice"
    last_name          = "Nakato"
    phone_number       = "+256700123456"
    place_of_residence = "Kampala"
    collector          = $collector.id
} $adminToken

$memberPk = $member.id
$memberId = $member.membership_id      # e.g. MEM001
$memberUsername = "alicenakato"        # auto-generated from first_name + last_name
```

### Step 3: Admin issues a 6-digit activation code (`POST /api/members/<id>/issue-activation-code/`)
- **Expected:** `HTTP 200` with `{membership_id, activation_code, expires_at}`.
- The code is returned **once** to the admin, stored hashed in DB, audited in `AdminCodeAuditLog`, and **never** printed to server logs.

```powershell
$issuedAct = Invoke-Api POST "/api/members/$memberPk/issue-activation-code/" $null $adminToken
$activationCode = $issuedAct.activation_code
```

### Step 4: Activate member in one step (`POST /api/mobile/auth/register/`)
- **Expected:** `HTTP 201` with `token`, `access`, `refresh`, and `user` (`role: "member"`).

```powershell
$activated = Invoke-Api POST "/api/mobile/auth/register/" @{
    user_id  = $memberId
    username = $memberUsername
    code     = $activationCode
    password = "MemberStrongPass123!"
}
```

### Step 5: Member login (`POST /api/mobile/auth/login/`) + role isolation check
- **Expected:**
  - `POST /api/mobile/auth/login/` → `HTTP 200`
  - `GET /api/members/` and `GET /api/members/reset-requests/` with member token → `HTTP 403`

```powershell
$login = Invoke-Api POST "/api/mobile/auth/login/" @{
    username = $memberUsername
    password = "MemberStrongPass123!"
}
$memberToken   = $login.token
$memberRefresh = $login.refresh

Invoke-Api GET "/api/members/" $null $memberToken
Invoke-Api GET "/api/members/reset-requests/" $null $memberToken
```

### Step 6: GET and PATCH profile (`/api/mobile/profile/`)
- **Expected:** `GET` → `200`; `PATCH` with valid preset/language → `200`; `PATCH` with arbitrary URL → `400`.

```powershell
Invoke-Api GET "/api/mobile/profile/" $null $memberToken

Invoke-Api PATCH "/api/mobile/profile/" @{
    avatar_id = "preset_teal"
    language  = "Luganda"
} $memberToken

Invoke-Api PATCH "/api/mobile/profile/" @{
    avatar_url = "https://evil.example/pic.png"
} $memberToken
```

### Step 7: Member submits forgot-password request (`POST /api/mobile/auth/forgot-password/`)
- **Expected:** `HTTP 200` with `{"message": "Ask your SACCO admin for a reset code."}` (identical for known or unknown IDs; sends **no SMS**).

```powershell
Invoke-Api POST "/api/mobile/auth/forgot-password/" @{
    user_id = $memberId
}
```

### Step 8: Admin checks open reset requests & issues a reset code
- **Expected:**
  - `GET /api/members/reset-requests/` → `HTTP 200` showing Alice's open request.
  - `POST /api/members/<id>/issue-reset-code/` → `HTTP 200` with `{membership_id, reset_code, expires_at}` (2h expiry, hashed, audited, closes the open request).
  - Re-checking `GET /api/members/reset-requests/` → `HTTP 200` with `count: 0`.

```powershell
Invoke-Api GET "/api/members/reset-requests/" $null $adminToken

$issuedReset = Invoke-Api POST "/api/members/$memberPk/issue-reset-code/" $null $adminToken
$resetOtp = $issuedReset.reset_code

Invoke-Api GET "/api/members/reset-requests/" $null $adminToken
```

### Step 9: Verify code (`POST /api/mobile/auth/verify-code/`) & Reset password (`POST /api/mobile/auth/reset-password/`)
- **Expected:**
  - `verify-code/` → `HTTP 200` with `{"reset_token": "<uuid>"}`.
  - `reset-password/` → `HTTP 200` (`Password reset successful.`), revoking all previous sessions.
  - Old refresh token → `HTTP 401`; login with new password → `HTTP 200`.

```powershell
$verified = Invoke-Api POST "/api/mobile/auth/verify-code/" @{
    user_id = $memberId
    code    = $resetOtp
}
$resetToken = $verified.reset_token

Invoke-Api POST "/api/mobile/auth/reset-password/" @{
    reset_token = $resetToken
    password    = "BrandNewPass456!"
}

Invoke-Api POST "/api/mobile/auth/token/refresh/" @{
    refresh = $memberRefresh
}

$relogin = Invoke-Api POST "/api/mobile/auth/login/" @{
    username = $memberUsername
    password = "BrandNewPass456!"
}
$memberToken   = $relogin.token
$memberRefresh = $relogin.refresh
```

### Step 10: Change password, Logout, and Refresh after logout
- **Expected:** `change-password/` → `200`; `logout/` → `200`; `token/refresh/` → `401`.

```powershell
Invoke-Api POST "/api/mobile/auth/change-password/" @{
    current_password = "BrandNewPass456!"
    new_password     = "ChangedPass789!"
    confirm_password = "ChangedPass789!"
} $memberToken

Invoke-Api POST "/api/mobile/auth/logout/" @{
    refresh = $memberRefresh
} $memberToken

Invoke-Api POST "/api/mobile/auth/token/refresh/" @{
    refresh = $memberRefresh
}
```

---

## 4. Release Checklist Note (SMS_BACKEND)

- **Production `.env`:** Set `SMS_BACKEND=egosms` **only** for the existing deposit & welcome SMS (`SMSService.send_savings_notification`). Member activation and password reset no longer use SMS.
- **Green / staging / local:** Keep `SMS_BACKEND=fake` and `MOBILE_AUTH_ENABLED=false` until soak is complete.
- **Configurable env vars for admin-issued codes:**
  - `ADMIN_RESET_CODE_EXPIRY_HOURS` (default `2`)
  - `ADMIN_MAX_CODES_PER_MEMBER_PER_DAY` (default `10`)

---

## 5. Cleanup

Stop `runserver` in Terminal 1 (`Ctrl+C`), then delete the temporary files:

```powershell
Remove-Item (Join-Path $env:TEMP "hh_manual_test.sqlite3"), (Join-Path $env:TEMP "local_sqlite_settings.py") -ErrorAction SilentlyContinue
```
