# 0.86.0 (D181, D182): a staff member's emailed reply held for them to confirm
# (hold ``staff_confirm``, actions ``staff_reply`` / ``staff_not_mine``) and
# Other email moved to a topic address (action ``move_topic`` + ``topic``).
#
# INTEGRATOR NOTE: numbered 0049 on purpose. The 0.86.0 integrator re-points
# ``dependencies`` past compact PDFs (0047) and test phone (0048); on this
# branch it follows 0046, the newest comms migration on main.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("comms", "0046_held_outcome_expired"),
    ]

    operations = [
        migrations.AddField(
            model_name="inboxaction",
            name="topic",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="comms.inboxtopicaddress",
            ),
        ),
        migrations.AlterField(
            model_name="inboundemail",
            name="hold",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Not held"),
                    ("no_match", "No reply code or message ID matched a thread"),
                    (
                        "unknown_sender",
                        "The sender is not an address known for that person",
                    ),
                    ("not_checked", "The mail server could not confirm the sender"),
                    ("cannot_post", "The sender cannot post on that thread"),
                    ("vote_reply", "Replies cannot vote or answer"),
                    ("rate_limit", "More than 20 emails in an hour from this sender"),
                    ("topic", "New email to a topic address"),
                    ("other", "Other email"),
                    (
                        "staff_confirm",
                        "A staff member's emailed reply waits for them to confirm",
                    ),
                ],
                max_length=16,
            ),
        ),
        migrations.AlterField(
            model_name="inboxaction",
            name="kind",
            field=models.CharField(
                choices=[
                    ("add_to_item", "Added to an item"),
                    ("confirm_add", "Confirmed and added to the thread"),
                    ("new_item", "Made into a new item"),
                    ("link_person", "Linked to a person"),
                    ("save_address_propose", "Proposed saving the address"),
                    ("save_address_approve", "Approved saving the address"),
                    ("save_address_refuse", "Refused saving the address"),
                    ("save_address", "Saved the address (fresh check)"),
                    ("file", "Filed"),
                    ("block", "Blocked the sender"),
                    ("unblock", "Unblocked a sender"),
                    ("delete_junk", "Deleted as junk"),
                    ("purge_originals", "Purged stored originals"),
                    ("purge_propose", "Proposed a purge of stored originals"),
                    ("retention", "Originals past the keeping period removed"),
                    ("arc_paper", "Filed on an ARC request as a paper form"),
                    ("arc_paper_returned", "Paper form returned to the Inbox"),
                    ("file_under", "Filed under an item"),
                    ("retag", "Tags changed"),
                    ("claim", "Handling it"),
                    ("take_over", "Took over handling it"),
                    ("release", "Stopped handling it"),
                    ("snooze", "Snoozed"),
                    ("snooze_end", "Back from snooze"),
                    ("follow_up", "Follow-up reminder set"),
                    ("follow_up_done", "Follow-up done"),
                    ("staff_reply", "Confirmed by its staff member and posted"),
                    ("staff_not_mine", "Not sent by the staff member it was for"),
                    ("move_topic", "Moved to a topic address"),
                ],
                max_length=24,
            ),
        ),
    ]
