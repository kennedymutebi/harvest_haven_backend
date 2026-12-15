"""
Conservative Stage 0 role backfill migration (self-contained — no app imports).

Sets role='admin' ONLY when:
  - user.is_staff is True, OR
  - user.is_superuser is True, OR
  - a PendingApproval row exists for the user.

Everyone else remains role='member'. Run `python manage.py audit_user_roles`
after migrating to review any edge-case records before enforcing permissions.
"""

from django.db import migrations


def backfill_user_roles(apps, schema_editor):
    User = apps.get_model('authentication', 'User')
    PendingApproval = apps.get_model('authentication', 'PendingApproval')

    pending_user_ids = set(
        PendingApproval.objects.values_list('user_id', flat=True)
    )

    admin_ids = []
    member_ids = []

    for row in User.objects.values('id', 'is_staff', 'is_superuser').iterator():
        is_admin = (
            bool(row['is_staff'])
            or bool(row['is_superuser'])
            or (row['id'] in pending_user_ids)
        )
        if is_admin:
            admin_ids.append(row['id'])
        else:
            member_ids.append(row['id'])

    if admin_ids:
        User.objects.filter(id__in=admin_ids).update(role='admin')
    if member_ids:
        User.objects.filter(id__in=member_ids).update(role='member')


def reverse_backfill_user_roles(apps, schema_editor):
    User = apps.get_model('authentication', 'User')
    User.objects.all().update(role='member')


class Migration(migrations.Migration):

    dependencies = [
        ('authentication', '0007_user_role'),
    ]

    operations = [
        migrations.RunPython(backfill_user_roles, reverse_backfill_user_roles),
    ]
