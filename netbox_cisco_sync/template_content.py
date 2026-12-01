"""Rozszerzenia standardowych stron NetBox dla zadań synchronizacji."""

from urllib.parse import urlsplit

from django.urls import reverse
from netbox.plugins import PluginTemplateExtension

from .jobs import (
    BULK_JOB_NAME, VMANAGE_INTERFACE_REFRESH_JOB_NAME,
    CATALYST_BULK_JOB_NAME, CATALYST_INTERFACE_REFRESH_JOB_NAME,
    MERAKI_BULK_JOB_NAME, MERAKI_INTERFACE_REFRESH_JOB_NAME,
)


def bulk_job_list_url(job_name):
    """Wskaż listę platformy, do której wolno wrócić z danego zadania."""
    names = {
        BULK_JOB_NAME: "devicevmanageconfig_list",
        VMANAGE_INTERFACE_REFRESH_JOB_NAME: "devicevmanageconfig_list",
        CATALYST_BULK_JOB_NAME: "devicecatalystcenterconfig_list",
        CATALYST_INTERFACE_REFRESH_JOB_NAME: "devicecatalystcenterconfig_list",
        MERAKI_BULK_JOB_NAME: "devicemerakiconfig_list",
        MERAKI_INTERFACE_REFRESH_JOB_NAME: "devicemerakiconfig_list",
    }
    name = names.get(job_name)
    return reverse(f"plugins:netbox_cisco_sync:{name}") if name else ""


class BulkJobReturn(PluginTemplateExtension):
    """Dodaj powrót wyłącznie do stron zbiorczych zadań pluginu."""

    models = ["core.job"]

    def alerts(self):
        job = self.context["object"]
        list_url = bulk_job_list_url(job.name)
        if not list_url:
            return ""
        request = self.context["request"]
        return_url = request.GET.get("cisco_sync_return", "")
        # Akceptujemy wyłącznie względny adres właściwej listy platformy.
        try:
            parsed = urlsplit(return_url)
            if parsed.scheme or parsed.netloc or parsed.path != list_url:
                return_url = ""
        except ValueError:
            # Błędny parametr powrotu nie może blokować standardowej strony joba.
            return_url = ""
        return self.render("netbox_cisco_sync/inc/bulk_job_return.html", {
            "bulk_job_return": {
                "jobId": job.pk,
                "apiUrl": reverse("core-api:job-detail", kwargs={"pk": job.pk}),
                "listUrl": list_url,
                "returnUrl": return_url,
            },
        })


template_extensions = [BulkJobReturn]
