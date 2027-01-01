"""Obsługuj HTTP 500 członkostwa LAG domyślnie, bez dodatkowego ustawienia."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("netbox_cisco_sync", "0012_catalyst_incomplete_lag_membership")]
    operations = [
        migrations.RemoveField(
            model_name="catalystcenterconfig",
            name="allow_incomplete_lag_membership",
        ),
    ]
