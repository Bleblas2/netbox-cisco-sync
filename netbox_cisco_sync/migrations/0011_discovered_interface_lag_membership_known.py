"""Zachowaj informację o niedostępnym członkostwie LAG w cache."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("netbox_cisco_sync", "0010_discovered_interface_lag")]
    operations = [
        migrations.AddField(
            model_name="discoveredinterface",
            name="lag_membership_known",
            field=models.BooleanField(default=True),
        ),
    ]
