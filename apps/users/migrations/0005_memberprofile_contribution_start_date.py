from datetime import date

from django.db import migrations, models


def backfill_contribution_start_date(apps, schema_editor):
    MemberProfile = apps.get_model("users", "MemberProfile")
    profiles = MemberProfile.objects.exclude(joined_at__isnull=True).only("id", "joined_at")
    for profile in profiles.iterator():
        profile.contribution_start_date = date(profile.joined_at.year, profile.joined_at.month, 1)
        profile.save(update_fields=["contribution_start_date"])


class Migration(migrations.Migration):
    dependencies = [("users", "0004_alter_memberprofile_next_of_kin_phone_and_more")]

    operations = [
        migrations.AddField(
            model_name="memberprofile",
            name="contribution_start_date",
            field=models.DateField(blank=True, help_text="First contribution period the member is expected to participate in.", null=True),
        ),
        migrations.RunPython(backfill_contribution_start_date, migrations.RunPython.noop),
    ]
