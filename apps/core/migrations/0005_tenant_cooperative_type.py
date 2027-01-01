from django.db import migrations, models

class Migration(migrations.Migration):

    dependencies = [
        ("core", "0004_tenantsettings_new_member_contribution_start"),
    ]

    operations = [
        migrations.AddField(
            model_name="tenant",
            name="cooperative_type",
            field=models.CharField(
                choices=[
                    ("academic", "Academic / institutional"),
                    ("workplace", "Workplace / staff"),
                    ("community", "Community"),
                    ("savings_credit", "Savings and credit"),
                    ("housing", "Housing"),
                    ("agricultural", "Agricultural"),
                    ("multipurpose", "Multipurpose"),
                    ("other", "Other"),
                ],
                db_index=True,
                default="other",
                help_text="The kind of cooperative. This guides the labels used for member details.",
                max_length=24,
            ),
        ),
    ]
