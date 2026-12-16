"""Dodaj jawną zgodę na niepełne dane LAG i zachowaj powód w cache."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("netbox_cisco_sync", "0011_discovered_interface_lag_membership_known")]
    operations = [
        migrations.AddField(
            model_name="catalystcenterconfig",
            name="allow_incomplete_lag_membership",
            field=models.BooleanField(
                default=False,
                verbose_name="Allow incomplete LAG membership on HTTP 500",
                help_text=(
                    "Continue importing interfaces if the port-channel membership API returns HTTP 500. "
                    "Show a warning, do not infer members, and preserve existing NetBox LAG assignments."
                ),
            ),
        ),
        migrations.AddField(
            model_name="discoveredinterface",
            name="lag_membership_error",
            field=models.CharField(max_length=255, blank=True, default=""),
        ),
    ]
