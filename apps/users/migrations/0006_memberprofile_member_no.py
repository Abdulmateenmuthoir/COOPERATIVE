from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0005_memberprofile_contribution_start_date"),
    ]

    operations = [
        migrations.AddField(
            model_name="memberprofile",
            name="member_no",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Member number assigned by the cooperative.",
                max_length=50,
            ),
        ),
    ]
