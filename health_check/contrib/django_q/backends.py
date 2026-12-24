import logging
import socket

from django_q.conf import Conf
from django_q.status import Stat

from health_check.backends import BaseHealthCheckBackend
from health_check.conf import get_setting
from health_check.exceptions import ServiceUnavailable

_logger = logging.getLogger("django_health_check_full_of_juice")

_DEFAULT_UNHEALTHY_STATUSES = frozenset({"Stopping", "Stopped"})


class _DjangoQBaseHealthCheck(BaseHealthCheckBackend):
    """Shared base for Django-Q cluster health checks."""

    critical_service = True
    local_only = False
    cluster_name = None

    def __init__(self, cluster_name=None):
        super().__init__()
        # a subclass may have set its own
        if cluster_name is not None:
            self.cluster_name = cluster_name

    def identifier(self):
        # one for each cluster, so that a subset can have a check for each queue
        if self.cluster_name:
            return f"{super().identifier()}: {self.cluster_name}"
        return super().identifier()

    def _resolve_cluster_name(self):
        """Return the name of the only cluster to look at, or ``None`` for all of them."""
        return self.cluster_name or get_setting("DJANGO_Q_CLUSTER_NAME")

    def _resolve_unhealthy_statuses(self):
        statuses = get_setting("DJANGO_Q_UNHEALTHY_STATUSES", default_value=_DEFAULT_UNHEALTHY_STATUSES)
        return frozenset(statuses)

    def _get_stats(self):
        return Stat.get_all()

    def check_status(self):
        only_cluster = self._resolve_cluster_name()
        cluster_name = only_cluster or Conf.CLUSTER_NAME
        unhealthy_statuses = self._resolve_unhealthy_statuses()

        try:
            stats = self._get_stats()
        except Exception as exc:
            self.add_error(
                ServiceUnavailable("Unable to read Django-Q cluster heartbeats"),
                exc,
            )
            return

        if only_cluster:
            # A stat saved by django-q2-full-of-juice 0.6.0 or earlier has no name: it may be of this cluster.
            stats = [stat for stat in stats if getattr(stat, "cluster_name", None) in (None, only_cluster)]

        if self.local_only:
            current_host = socket.gethostname()
            stats = [stat for stat in stats if getattr(stat, "host", None) == current_host]
            scope_label = "local"
            scope_detail = f" on host {current_host}"
        else:
            scope_label = "fleet"
            scope_detail = ""

        if not stats:
            _logger.warning(
                "No Django-Q %s heartbeats found for cluster %s%s",
                scope_label,
                cluster_name,
                scope_detail,
            )
            self.add_error(
                ServiceUnavailable(
                    f"No Django-Q {scope_label} heartbeats found for cluster {cluster_name}{scope_detail}"
                ),
            )
            return

        if any(getattr(stat, "status", None) not in unhealthy_statuses for stat in stats):
            return

        for stat in stats:
            name = getattr(stat, "cluster_name", None) or cluster_name
            self.add_error(
                ServiceUnavailable(f"Django-Q cluster {name} reported unhealthy status {stat.status!r}"),
            )


class DjangoQClusterHealthCheck(_DjangoQBaseHealthCheck):
    """
    Fleet-level Django-Q heartbeat check.

    Passes when at least one Django-Q sentinel has published a recent
    heartbeat with a healthy status. One that is stopping, or that stopped
    and has not expired yet, only fails the check when there is no healthy
    one. Suitable for the `integrations` subset on the web tier.

    Looks at the clusters of all queues, unless `cluster_name` or
    `HEALTH_CHECK["DJANGO_Q_CLUSTER_NAME"]` has the name of one. That needs
    `django-q2-full-of-juice` 0.7.0: the clusters of earlier versions do not
    tell their name, so they always count.
    """

    local_only = False


class DjangoQLocalHealthCheck(_DjangoQBaseHealthCheck):
    """
    Pod-local Django-Q heartbeat check.

    Same as :class:`DjangoQClusterHealthCheck` but only looks at heartbeats
    from the current host. A wedged or dead sentinel disappears when its last
    heartbeat expires: after 10 seconds plus two `guard_cycle`, 11 seconds by
    default.

    For the liveness probe of a worker pod, prefer the `heartbeat_file` setting
    of `django-q2-full-of-juice`, which does not need to load Django:
    https://tinuvi.github.io/django-q2-full-of-juice/cluster/#health_checks
    """

    local_only = True
