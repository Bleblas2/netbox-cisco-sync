"""Cykliczna synchronizacja i retencja historii zarejestrowane jako zadania NetBox."""

from datetime import timedelta
from time import monotonic
from functools import wraps

from rq.timeouts import JobTimeoutException

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.choices import JobIntervalChoices
from netbox.jobs import JobRunner, system_job

from .choices import SyncModeChoices, SyncStatusChoices, SyncTriggerChoices
from .catalyst_services import collect_catalyst_config
from .meraki_services import collect_meraki_config
from .connectors.meraki import MerakiConnector
from .connectors.vmanage import VmanageConnector
from .engine import sync_collected_device
from .models import (
    CatalystCenterConfig,
    DeviceCatalystCenterConfig,
    DeviceVmanageConfig,
    DeviceMerakiConfig,
    MerakiConfig,
    SyncRun,
    VmanageSyncConfig,
    record_changes,
    record_created_objects,
)
from .services import collect_config_details, discover_devices
from .plugin_settings import plugin_setting
from .request_limits import session_time_budget

BULK_JOB_NAME = "Bulk vManage Sync and Apply"
VMANAGE_INTERFACE_REFRESH_JOB_NAME = "Bulk vManage Interface Refresh"
CATALYST_BULK_JOB_NAME = "Bulk Catalyst Center Sync and Apply"
CATALYST_INTERFACE_REFRESH_JOB_NAME = "Bulk Catalyst Center Interface Refresh"
MERAKI_BULK_JOB_NAME = "Bulk Meraki Sync and Apply"
MERAKI_INTERFACE_REFRESH_JOB_NAME = "Bulk Meraki Interface Refresh"
SCHEDULED_JOB_NAME = "Scheduled vManage Sync"
ACTIVE_JOB_STATUSES = ("pending", "scheduled", "running")
SCHEDULED_JOB_BLOCKING_STATUSES = ("running",)


def active_sync_job(*names, statuses=ACTIVE_JOB_STATUSES):
    """Znajdź aktywny job zapisujący dane vManage i zapobiegaj konkurencyjnemu Apply."""
    from core.models import Job

    return Job.objects.filter(
        name__in=names,
        status__in=statuses,
    ).order_by("-created").first()


def _apply_source_config(config, settings, collector, relation, trigger, logger=None):
    """Zastosuj snapshot i zapisz wspólny audyt jednej platformy atomowo."""
    data = None
    try:
        data = collector()
        with transaction.atomic():
            result, device = sync_collected_device(config, data, settings, apply=True)
            run = SyncRun.objects.create(
                **{relation: config}, device=device, trigger=trigger,
                mode=SyncModeChoices.APPLY,
                status=SyncStatusChoices.SKIPPED if result.skipped else SyncStatusChoices.OK,
                devices_created=result.devices_created, devices_updated=result.devices_updated,
                interfaces_created=result.interfaces_created, interfaces_updated=result.interfaces_updated,
                ips_created=result.ips_created, macs_created=result.macs_created,
                fhrp_groups_created=result.fhrp_groups_created,
                message=result.message, source_data=data.to_dict(),
            )
            record_created_objects(run, result.created_objects)
            record_changes(run, result.changes)
            config.device = device
            config.last_sync_at = timezone.now()
            config.last_sync_status = run.status
            config.last_sync_message = result.message[:255]
            config.save(update_fields=("device", "last_sync_at", "last_sync_status", "last_sync_message"))
            return run.status
    except JobTimeoutException:
        raise
    except Exception as exc:  # noqa: BLE001 - błąd urządzenia nie zatrzymuje całej serii.
        run = SyncRun.objects.create(
            **{relation: config}, trigger=trigger,
            mode=SyncModeChoices.APPLY, status=SyncStatusChoices.FAILED,
            message=str(exc), source_data=data.to_dict() if data is not None else {},
        )
        if logger:
            logger.error(f"{config}: {exc}")
        return run.status



def apply_config(config, settings, client, trigger, logger=None):
    """Zastosuj vManage wyłącznie z lokalnego cache."""
    return _apply_source_config(
        config, settings,
        lambda: collect_config_details(config, client=client, settings=settings, refresh_missing=False),
        "config", trigger, logger,
    )


def enabled_configs():
    """Zwróć deterministyczną listę włączonych Edge mających mapowanie Site."""
    return DeviceVmanageConfig.objects.filter(
        enabled=True,
        netbox_site__isnull=False,
    ).select_related("netbox_site", "device").order_by("hostname", "system_ip")


def enabled_catalyst_configs(settings=None):
    """Zwróć włączone urządzenia CCC zgodne z filtrem Family/Role i Site."""
    settings = settings or CatalystCenterConfig.get()
    queryset = DeviceCatalystCenterConfig.objects.filter(
        enabled=True,
        netbox_site__isnull=False,
    ).select_related("netbox_site", "device").order_by("hostname", "management_ip")
    allowed = [value.strip() for value in settings.import_device_roles.split(",") if value.strip()]
    if allowed:
        # Jedno pole Settings filtruje po dwóch niezależnych polach źródłowych.
        # Każda wartość rozdzielona przecinkiem działa jako alternatywa OR.
        role_filter = Q()
        for value in allowed:
            role_filter |= Q(catalyst_role__iexact=value) | Q(catalyst_family__iexact=value)
        queryset = queryset.filter(role_filter)
    return queryset


def apply_catalyst_config(config, settings, trigger, logger=None):
    """Zastosuj Catalyst Center wyłącznie z lokalnego cache."""
    return _apply_source_config(
        config, settings,
        lambda: collect_catalyst_config(config, settings=settings, refresh_missing=False),
        "catalyst_config", trigger, logger,
    )


def enabled_meraki_configs(settings=None):
    """Zwróć włączone urządzenia Meraki zgodne z filtrem rodzin i mapowaniem Site."""
    settings = settings or MerakiConfig.get()
    queryset = DeviceMerakiConfig.objects.filter(
        enabled=True, netbox_site__isnull=False,
    ).select_related("netbox_site", "device").order_by("hostname", "serial_number")
    allowed = [value.strip() for value in settings.import_device_families.split(",") if value.strip()]
    if allowed:
        family_filter = Q()
        for value in allowed:
            family_filter |= Q(product_family__iexact=value)
        queryset = queryset.filter(family_filter)
    return queryset


def apply_meraki_config(config, settings, client, trigger, logger=None):
    """Zastosuj Meraki wyłącznie z lokalnego cache."""
    return _apply_source_config(
        config, settings,
        lambda: collect_meraki_config(config, client=client, settings=settings, refresh_missing=False),
        "meraki_config", trigger, logger,
    )


def sync_session_timeout_seconds():
    """Odczytaj dodatni całkowity limit czasu sesji z konfiguracji pluginu."""
    value = plugin_setting("sync_session_timeout_seconds")
    if type(value) is not int or value <= 0:
        raise ValueError("sync_session_timeout_seconds must be a positive integer (seconds).")
    return value


class TimedSyncJob(JobRunner):
    """Ogranicz czas pracy serii Refresh i Apply niezależnie od ustawień kolejki."""

    @classmethod
    def enqueue(cls, *args, **kwargs):
        kwargs["job_timeout"] = sync_session_timeout_seconds()
        return super().enqueue(*args, **kwargs)


class BulkVmanageSyncJob(TimedSyncJob):
    """Ręczny Apply wszystkich włączonych urządzeń, uruchamiany z listy UI."""
    class Meta:
        name = BULK_JOB_NAME

    def run(self, *args, **kwargs):
        settings = VmanageSyncConfig.get()
        if not settings.enabled:
            message = "vManage integration is disabled in Settings."
            self.logger.info(message)
            return message
        configs = enabled_configs()
        config_ids = kwargs.get("config_ids")
        if config_ids is not None:
            configs = configs.filter(pk__in=config_ids)
        total = configs.count()
        if total == 0:
            message = "No enabled vManage devices with a NetBox Site mapping."
            self.logger.info(message)
            return message

        return apply_configs(
            self, "vManage", configs,
            lambda config: apply_config(
                config, settings, None, SyncTriggerChoices.MANUAL, self.logger,
            ),
        )


class BulkVmanageInterfaceRefreshJob(TimedSyncJob):
    """Odśwież cache zaznaczonych urządzeń vManage bez wykonywania Apply."""

    class Meta:
        name = VMANAGE_INTERFACE_REFRESH_JOB_NAME

    def run(self, *args, **kwargs):
        settings = VmanageSyncConfig.get()
        configs = DeviceVmanageConfig.objects.filter(pk__in=kwargs.get("config_ids", [])).order_by("hostname")
        return refresh_interface_configs(
            self, "vManage", configs,
            lambda config: collect_config_details(config, settings=settings, include_unselected=True, force_refresh=True),
        )


class BulkCatalystCenterSyncJob(TimedSyncJob):
    """Ręczny Apply wszystkich włączonych urządzeń Catalyst Center."""

    class Meta:
        name = CATALYST_BULK_JOB_NAME

    def run(self, *args, **kwargs):
        settings = CatalystCenterConfig.get()
        if not settings.enabled:
            message = "Catalyst Center integration is disabled in Settings."
            self.logger.info(message)
            return message
        configs = enabled_catalyst_configs(settings)
        config_ids = kwargs.get("config_ids")
        if config_ids is not None:
            configs = configs.filter(pk__in=config_ids)
        return apply_configs(
            self, "Catalyst Center", configs,
            lambda config: apply_catalyst_config(
                config, settings, SyncTriggerChoices.MANUAL, self.logger,
            ),
        )


class BulkCatalystCenterInterfaceRefreshJob(TimedSyncJob):
    """Odśwież cache interfejsów zaznaczonych urządzeń bez wykonywania Apply."""

    class Meta:
        name = CATALYST_INTERFACE_REFRESH_JOB_NAME

    def run(self, *args, **kwargs):
        settings = CatalystCenterConfig.get()
        if not settings.enabled:
            message = "Catalyst Center integration is disabled in Settings."
            self.logger.info(message)
            return message
        config_ids = kwargs.get("config_ids") or []
        configs = DeviceCatalystCenterConfig.objects.filter(pk__in=config_ids).order_by(
            "hostname", "management_ip"
        )
        return refresh_interface_configs(
            self, "Catalyst Center", configs,
            lambda config: collect_catalyst_config(
                config, settings=settings, include_unselected=True, force_refresh=True,
            ),
        )


class BulkMerakiSyncJob(TimedSyncJob):
    """Ręczny Apply wszystkich włączonych urządzeń Meraki Dashboard."""

    class Meta:
        name = MERAKI_BULK_JOB_NAME

    def run(self, *args, **kwargs):
        settings = MerakiConfig.get()
        if not settings.enabled:
            message = "Meraki integration is disabled in Settings."
            self.logger.info(message)
            return message
        configs = enabled_meraki_configs(settings)
        config_ids = kwargs.get("config_ids")
        if config_ids is not None:
            configs = configs.filter(pk__in=config_ids)
        return apply_configs(
            self, "Meraki", configs,
            lambda config: apply_meraki_config(
                config, settings, None, SyncTriggerChoices.MANUAL, self.logger,
            ),
        )


class BulkMerakiInterfaceRefreshJob(TimedSyncJob):
    """Odśwież cache zaznaczonych urządzeń Meraki bez wykonywania Apply."""

    class Meta:
        name = MERAKI_INTERFACE_REFRESH_JOB_NAME

    def run(self, *args, **kwargs):
        settings = MerakiConfig.get()
        configs = DeviceMerakiConfig.objects.filter(pk__in=kwargs.get("config_ids", [])).order_by("hostname")
        return refresh_interface_configs(
            self, "Meraki", configs,
            lambda config: collect_meraki_config(config, settings=settings, include_unselected=True, force_refresh=True),
        )


def record_bulk_outcome(runner, *, total, ok, skipped=0, failed=0, timed_out=False):
    """Zapisz wynik serii niezależnie od technicznego statusu zakończenia joba."""
    data = dict(runner.job.data or {})
    data["cisco_sync_outcome"] = {
        "total": total, "ok": ok, "skipped": skipped, "failed": failed,
        "timed_out": timed_out,
        "success": total > 0 and ok == total and skipped == 0 and failed == 0 and not timed_out,
    }
    runner.job.data = data
    runner.job.save(update_fields=("data",))


def _with_session_budget(callback):
    """Przekaż wspólny budżet do żądań wykonywanych przez collectory."""
    @wraps(callback)
    def wrapped(*args, **kwargs):
        with session_time_budget(sync_session_timeout_seconds()):
            return callback(*args, **kwargs)
    return wrapped


@_with_session_budget
def apply_configs(job, source_name, configs, apply_device):
    """Zakończ serię Apply po limicie czasu, zachowując ukończone Sync Run."""
    timeout_seconds = sync_session_timeout_seconds()
    total = configs.count()
    counts = {SyncStatusChoices.OK: 0, SyncStatusChoices.SKIPPED: 0, SyncStatusChoices.FAILED: 0}
    started = monotonic()
    timed_out = False
    try:
        for config in configs.iterator():
            if monotonic() - started >= timeout_seconds:
                timed_out = True
                break
            # Każdy Apply jest zatwierdzany osobno wraz ze swoim audytem.
            with transaction.atomic():
                status = apply_device(config)
            counts[status] += 1
    except JobTimeoutException:
        timed_out = True
    record_bulk_outcome(
        job, total=total, ok=counts[SyncStatusChoices.OK],
        skipped=counts[SyncStatusChoices.SKIPPED], failed=counts[SyncStatusChoices.FAILED],
        timed_out=timed_out,
    )
    message = source_bulk_result_message(source_name, total, counts)
    if timed_out:
        remaining = total - sum(counts.values())
        message += (
            f" Time limit of {timeout_seconds} seconds reached; "
            f"{remaining} not processed. Completed devices and Sync Runs were kept. "
            "Select the remaining devices to continue."
        )
        job.logger.warning(message)
    else:
        job.logger.info(message)
    return message


@_with_session_budget
def refresh_interface_configs(job, source_name, configs, collector):
    """Zachowaj ukończone cache i zakończ serię po wyczerpaniu limitu czasu."""
    timeout_seconds = sync_session_timeout_seconds()
    total = configs.count()
    refreshed = failed = 0
    timed_out = False
    started = monotonic()
    try:
        for config in configs.iterator():
            if monotonic() - started >= timeout_seconds:
                timed_out = True
                break
            try:
                # Wycofaj tylko bieżące urządzenie, gdy timeout przerwie Refresh.
                # Wcześniejsze urządzenia są już zatwierdzone osobno.
                with transaction.atomic():
                    collector(config)
                refreshed += 1
            except JobTimeoutException:
                # Timeout dotyczy całej serii, a nie błędu jednego urządzenia.
                raise
            except Exception as exc:  # noqa: BLE001 - błąd urządzenia nie zatrzymuje serii.
                failed += 1
                job.logger.error(f"{config}: {exc}")
    except JobTimeoutException:
        timed_out = True
    record_bulk_outcome(job, total=total, ok=refreshed, failed=failed, timed_out=timed_out)
    message = (
        f"{source_name} interface refresh finished: {total} selected, "
        f"{refreshed} refreshed, {failed} failed. "
    )
    if timed_out:
        remaining = total - refreshed - failed
        message += (
            f"Time limit of {timeout_seconds} seconds reached; "
            f"{remaining} not processed. Completed interface caches were kept. "
            "Refresh the remaining devices to continue. "
        )
    message += "No changes were applied to NetBox devices."
    if timed_out:
        job.logger.warning(message)
    else:
        job.logger.info(message)
    return message


def bulk_result_message(total, counts):
    """Zbuduj jednoznaczne podsumowanie widoczne na stronie zakończonego joba."""
    return source_bulk_result_message("vManage", total, counts)


def source_bulk_result_message(source, total, counts):
    return (
        f"Bulk {source} sync finished: {total} device(s), "
        f"{counts[SyncStatusChoices.OK]} OK, "
        f"{counts[SyncStatusChoices.SKIPPED]} skipped, "
        f"{counts[SyncStatusChoices.FAILED]} failed."
    )


@system_job(interval=60)
class ScheduledVmanageSyncJob(JobRunner):
    """Co godzinę sprawdź, czy według Settings należy wykonać synchronizację."""
    class Meta:
        name = SCHEDULED_JOB_NAME

    def run(self, *args, **kwargs):
        settings = VmanageSyncConfig.get()
        if not settings.enabled or settings.sync_interval_hours <= 0:
            self.logger.info("Scheduled vManage sync is disabled.")
            return
        if active_sync_job(BULK_JOB_NAME):
            self.logger.info("Scheduled vManage sync skipped: bulk sync is active.")
            return

        # Przed synchronizacją odświeżamy inventory i automatyczne mapowania Site.
        # Ręczne mapowania pozostają chronione przez manual_site_override.
        discover_devices()
        cutoff = timezone.now() - timedelta(hours=settings.sync_interval_hours)
        configs = enabled_configs()
        configs = configs.filter(last_sync_at__isnull=True) | configs.filter(last_sync_at__lte=cutoff)
        client = None
        if configs.filter(interfaces_last_refreshed__isnull=True).exists():
            client = VmanageConnector(settings).connect().client
        # Każdy Edge ma własną transakcję i Sync Run. Awaria jednego urządzenia
        # nie wycofuje poprawnie zsynchronizowanych urządzeń z tej samej serii.
        for config in configs.distinct():
            apply_config(
                config,
                settings,
                client,
                SyncTriggerChoices.SCHEDULED,
                self.logger,
            )


@system_job(interval=JobIntervalChoices.INTERVAL_DAILY)
class PruneVmanageSyncRunsJob(JobRunner):
    """Codziennie usuń wyłącznie starą historię, nigdy obiekty infrastruktury."""
    class Meta:
        name = "Prune vManage Sync history"

    def run(self, *args, **kwargs):
        keep_days = VmanageSyncConfig.get().history_keep_days
        if keep_days > 0:
            deleted, _ = SyncRun.objects.filter(created__lt=timezone.now() - timedelta(days=keep_days)).delete()
            self.logger.info(f"Pruned {deleted} old vManage sync history row(s).")
