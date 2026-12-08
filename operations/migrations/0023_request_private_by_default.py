# 0.86.0, D180 (owner 2026-12-08): owner requests are private to the person
# who raised them. Every request made before this release becomes private to
# its raiser (default False): the household saw them by design before, but no
# raiser ever chose to share, so the safe reading is "not shared". The raiser
# is always the person who asked (portal form, or the email they sent).

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("operations", "0022_us_english_labels"),
    ]

    operations = [
        migrations.AddField(
            model_name="ownerrequest",
            name="shared_with_household",
            field=models.BooleanField(default=False),
        ),
    ]
