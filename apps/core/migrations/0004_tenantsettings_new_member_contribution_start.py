from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0003_alter_tenant_primary_contact_phone")]

    operations = [
        migrations.AddField(
            model_name="tenantsettings",
            name="new_member_contribution_start",
            field=models.CharField(
                choices=[("joining_month", "Month the member joins"), ("next_month", "Month after the member joins")],
                default="joining_month",
                help_text="Default first contribution period for newly admitted members.",
                max_length=20,
            ),
        ),
    ]
