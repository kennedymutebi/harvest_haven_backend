# Generated for Stage 0 part (a): add explicit User.role field.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('authentication', '0006_memberprofile_collector'),
    ]

    operations = [
        migrations.AddField(
            model_name='user',
            name='role',
            field=models.CharField(
                choices=[('admin', 'Admin'), ('member', 'Member')],
                db_index=True,
                default='member',
                max_length=16,
            ),
        ),
    ]
