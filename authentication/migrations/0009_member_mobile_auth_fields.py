# Generated for Stage 1: mobile profile preferences, activation lockout, OTP purpose, reset token channel.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('authentication', '0008_backfill_user_roles'),
    ]

    operations = [
        migrations.AddField(
            model_name='memberprofile',
            name='activation_failed_attempts',
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='memberprofile',
            name='activation_failed_window_start',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='memberprofile',
            name='activation_locked_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='memberprofile',
            name='avatar_id',
            field=models.CharField(default='preset_green', max_length=32),
        ),
        migrations.AddField(
            model_name='memberprofile',
            name='mobile_activated_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='memberprofile',
            name='preferred_language',
            field=models.CharField(default='English', max_length=20),
        ),
        migrations.AddField(
            model_name='otptoken',
            name='purpose',
            field=models.CharField(
                choices=[
                    ('login', 'Login'),
                    ('password_reset', 'Password Reset'),
                    ('activation', 'Activation'),
                ],
                db_index=True,
                default='password_reset',
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name='otptoken',
            name='max_attempts',
            field=models.IntegerField(default=5),
        ),
        migrations.AlterField(
            model_name='otptoken',
            name='otp_type',
            field=models.CharField(
                choices=[
                    ('email', 'Email'),
                    ('sms', 'SMS'),
                    ('admin_issued', 'Admin Issued'),
                ],
                default='sms',
                max_length=16,
            ),
        ),
        migrations.AddIndex(
            model_name='otptoken',
            index=models.Index(
                fields=['user', 'purpose', 'is_used', 'expires_at'],
                name='otp_user_purp_used_exp_idx',
            ),
        ),
        migrations.AddField(
            model_name='passwordresettoken',
            name='channel',
            field=models.CharField(
                choices=[
                    ('admin_email', 'Admin Email'),
                    ('mobile_sms', 'Mobile SMS'),
                ],
                db_index=True,
                default='admin_email',
                max_length=16,
            ),
        ),
    ]
