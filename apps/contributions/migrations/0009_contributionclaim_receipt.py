from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("contributions", "0008_contributionclaim"),
    ]

    operations = [
        migrations.AddField(
            model_name="contributionclaim",
            name="receipt",
            field=models.FileField(
                blank=True,
                help_text="Optional payment receipt or transfer evidence (PDF, JPG or PNG).",
                null=True,
                upload_to="contribution-claims/%Y/%m/",
            ),
        ),
    ]
