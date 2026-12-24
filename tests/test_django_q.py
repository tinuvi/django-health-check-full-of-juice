from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from health_check.contrib.django_q.backends import (
    DjangoQClusterHealthCheck,
    DjangoQLocalHealthCheck,
)
from health_check.mixins import CheckMixin


def _stat(host="local-host", status="Idle", cluster_name="test-cluster"):
    return SimpleNamespace(host=host, status=status, cluster_name=cluster_name)


class TestDjangoQClusterHealthCheck(SimpleTestCase):
    STAT_GET_ALL = "health_check.contrib.django_q.backends.Stat.get_all"

    def test_passes_when_a_healthy_stat_is_present(self):
        check = DjangoQClusterHealthCheck()
        with patch(self.STAT_GET_ALL, return_value=[_stat(status="Idle")]):
            check.check_status()

        self.assertEqual(check.errors, [])

    def test_passes_when_multiple_healthy_stats_are_present(self):
        check = DjangoQClusterHealthCheck()
        stats = [_stat(host="host-a", status="Idle"), _stat(host="host-b", status="Working")]
        with patch(self.STAT_GET_ALL, return_value=stats):
            check.check_status()

        self.assertEqual(check.errors, [])

    def test_fails_when_no_heartbeats_are_published(self):
        check = DjangoQClusterHealthCheck()
        with patch(self.STAT_GET_ALL, return_value=[]):
            check.check_status()

        self.assertEqual(len(check.errors), 1)
        self.assertIn("no django-q fleet heartbeats", check.errors[0].message.lower())

    def test_fails_when_broker_read_raises(self):
        check = DjangoQClusterHealthCheck()
        with patch(self.STAT_GET_ALL, side_effect=ConnectionError("redis is down")):
            check.check_status()

        self.assertEqual(len(check.errors), 1)
        self.assertIn("unable to read django-q cluster heartbeats", check.errors[0].message.lower())

    def test_base_exceptions_propagate(self):
        """
        Broker-read catch-all is scoped to ``Exception``.

        Worker-shutdown signals (``KeyboardInterrupt``, ``SystemExit``) must not be
        converted into a routine health-check error.
        """
        check = DjangoQClusterHealthCheck()
        with patch(self.STAT_GET_ALL, side_effect=KeyboardInterrupt("ctrl-c")):
            with self.assertRaises(KeyboardInterrupt):
                check.check_status()

    def test_fails_when_status_is_stopped(self):
        check = DjangoQClusterHealthCheck()
        with patch(self.STAT_GET_ALL, return_value=[_stat(status="Stopped")]):
            check.check_status()

        self.assertEqual(len(check.errors), 1)
        self.assertIn("'stopped'", check.errors[0].message.lower())

    def test_fails_when_status_is_stopping(self):
        check = DjangoQClusterHealthCheck()
        with patch(self.STAT_GET_ALL, return_value=[_stat(status="Stopping")]):
            check.check_status()

        self.assertEqual(len(check.errors), 1)
        self.assertIn("'stopping'", check.errors[0].message.lower())

    def test_passes_when_at_least_one_stat_is_healthy(self):
        """
        A deploy leaves the status of the old cluster behind until it expires.

        It must not fail the check while another cluster is healthy.
        """
        check = DjangoQClusterHealthCheck()
        stats = [
            _stat(host="host-a", status="Stopped"),
            _stat(host="host-b", status="Idle"),
            _stat(host="host-c", status="Stopping"),
        ]
        with patch(self.STAT_GET_ALL, return_value=stats):
            check.check_status()

        self.assertEqual(check.errors, [])

    def test_reports_one_error_per_stat_when_all_are_unhealthy(self):
        check = DjangoQClusterHealthCheck()
        stats = [_stat(host="host-a", status="Stopped"), _stat(host="host-b", status="Stopping")]
        with patch(self.STAT_GET_ALL, return_value=stats):
            check.check_status()

        self.assertEqual(len(check.errors), 2)
        self.assertIn("'stopped'", check.errors[0].message.lower())
        self.assertIn("'stopping'", check.errors[1].message.lower())

    def test_unhealthy_status_set_is_overridable(self):
        check = DjangoQClusterHealthCheck()
        with (
            self.settings(HEALTH_CHECK={"DJANGO_Q_UNHEALTHY_STATUSES": {"Idle"}}),
            patch(self.STAT_GET_ALL, return_value=[_stat(status="Idle")]),
        ):
            check.check_status()

        self.assertEqual(len(check.errors), 1)
        self.assertIn("'idle'", check.errors[0].message.lower())

    def test_cluster_name_defaults_to_q_cluster_setting(self):
        check = DjangoQClusterHealthCheck()
        with patch(self.STAT_GET_ALL, return_value=[]):
            check.check_status()

        # Q_CLUSTER["name"] in tests/testapp/settings.py is "test-cluster".
        self.assertIn("test-cluster", check.errors[0].message)

    def test_cluster_name_setting_overrides_default(self):
        check = DjangoQClusterHealthCheck()
        with (
            self.settings(HEALTH_CHECK={"DJANGO_Q_CLUSTER_NAME": "custom-cluster"}),
            patch(self.STAT_GET_ALL, return_value=[]),
        ):
            check.check_status()

        self.assertIn("custom-cluster", check.errors[0].message)

    def test_looks_at_every_queue_without_a_cluster_name(self):
        check = DjangoQClusterHealthCheck()
        stats = [
            _stat(cluster_name="test-cluster", status="Stopped"),
            _stat(cluster_name="notifications", status="Idle"),
        ]
        with patch(self.STAT_GET_ALL, return_value=stats):
            check.check_status()

        self.assertEqual(check.errors, [])

    def test_passes_when_the_named_cluster_is_healthy(self):
        check = DjangoQClusterHealthCheck(cluster_name="notifications")
        stats = [
            _stat(cluster_name="test-cluster", status="Stopped"),
            _stat(cluster_name="notifications", status="Idle"),
        ]
        with patch(self.STAT_GET_ALL, return_value=stats):
            check.check_status()

        self.assertEqual(check.errors, [])

    def test_fails_when_only_other_clusters_are_healthy(self):
        check = DjangoQClusterHealthCheck(cluster_name="notifications")
        with patch(self.STAT_GET_ALL, return_value=[_stat(cluster_name="test-cluster", status="Idle")]):
            check.check_status()

        self.assertEqual(len(check.errors), 1)
        self.assertIn("heartbeats found for cluster notifications", check.errors[0].message)

    def test_fails_when_the_named_cluster_is_unhealthy(self):
        check = DjangoQClusterHealthCheck(cluster_name="notifications")
        stats = [
            _stat(cluster_name="test-cluster", status="Idle"),
            _stat(cluster_name="notifications", status="Stopped"),
        ]
        with patch(self.STAT_GET_ALL, return_value=stats):
            check.check_status()

        self.assertEqual(len(check.errors), 1)
        self.assertIn("cluster notifications reported unhealthy status 'Stopped'", check.errors[0].message)

    def test_cluster_name_setting_selects_the_cluster(self):
        check = DjangoQClusterHealthCheck()
        stats = [
            _stat(cluster_name="test-cluster", status="Idle"),
            _stat(cluster_name="notifications", status="Stopped"),
        ]
        with (
            self.settings(HEALTH_CHECK={"DJANGO_Q_CLUSTER_NAME": "notifications"}),
            patch(self.STAT_GET_ALL, return_value=stats),
        ):
            check.check_status()

        self.assertEqual(len(check.errors), 1)
        self.assertIn("cluster notifications", check.errors[0].message)

    def test_cluster_name_argument_wins_over_the_setting(self):
        check = DjangoQClusterHealthCheck(cluster_name="notifications")
        stats = [
            _stat(cluster_name="test-cluster", status="Stopped"),
            _stat(cluster_name="notifications", status="Idle"),
        ]
        with (
            self.settings(HEALTH_CHECK={"DJANGO_Q_CLUSTER_NAME": "test-cluster"}),
            patch(self.STAT_GET_ALL, return_value=stats),
        ):
            check.check_status()

        self.assertEqual(check.errors, [])

    def test_a_stat_without_a_name_counts_for_the_named_cluster(self):
        """
        Workers that run django-q2-full-of-juice 0.6.0 or earlier save no name.

        A deploy that updates the web tier before them must not fail the check.
        """
        without_name = _stat(cluster_name=None)
        without_attribute = SimpleNamespace(host="local-host", status="Idle")
        for stat in (without_name, without_attribute):
            with self.subTest(stat=stat), patch(self.STAT_GET_ALL, return_value=[stat]):
                check = DjangoQClusterHealthCheck(cluster_name="notifications")
                check.check_status()

                self.assertEqual(check.errors, [])

    def test_a_stopped_stat_without_a_name_fails_the_named_cluster(self):
        without_name = _stat(cluster_name=None, status="Stopped")
        without_attribute = SimpleNamespace(host="local-host", status="Stopped")
        for stat in (without_name, without_attribute):
            with self.subTest(stat=stat), patch(self.STAT_GET_ALL, return_value=[stat]):
                check = DjangoQClusterHealthCheck(cluster_name="notifications")
                check.check_status()

                self.assertEqual(len(check.errors), 1)
                self.assertIn("cluster notifications reported", check.errors[0].message)

    def test_cluster_name_has_to_match_in_full(self):
        check = DjangoQClusterHealthCheck(cluster_name="notifications")
        with patch(self.STAT_GET_ALL, return_value=[_stat(cluster_name="notifications-bulk")]):
            check.check_status()

        self.assertEqual(len(check.errors), 1)

    def test_a_subclass_can_set_the_cluster_name(self):
        class NotificationsHealthCheck(DjangoQClusterHealthCheck):
            cluster_name = "notifications"

        check = NotificationsHealthCheck()
        with patch(self.STAT_GET_ALL, return_value=[_stat(cluster_name="test-cluster")]):
            check.check_status()

        self.assertEqual(len(check.errors), 1)
        self.assertIn("cluster notifications", check.errors[0].message)
        self.assertEqual(DjangoQClusterHealthCheck(cluster_name="reports").cluster_name, "reports")

    def test_unhealthy_error_has_the_name_of_each_cluster(self):
        check = DjangoQClusterHealthCheck()
        stats = [_stat(cluster_name="notifications", status="Stopped"), _stat(cluster_name=None, status="Stopping")]
        with patch(self.STAT_GET_ALL, return_value=stats):
            check.check_status()

        self.assertEqual(len(check.errors), 2)
        self.assertIn("cluster notifications reported", check.errors[0].message)
        self.assertIn("cluster test-cluster reported", check.errors[1].message)

    def test_identifier_without_a_cluster_name(self):
        self.assertEqual(DjangoQClusterHealthCheck().identifier(), "DjangoQClusterHealthCheck")
        with self.settings(HEALTH_CHECK={"DJANGO_Q_CLUSTER_NAME": "notifications"}):
            self.assertEqual(DjangoQClusterHealthCheck().identifier(), "DjangoQClusterHealthCheck")

    def test_a_subset_can_have_one_check_for_each_queue(self):
        path = "health_check.contrib.django_q.backends.DjangoQClusterHealthCheck"
        entries = [(path, {"cluster_name": "test-cluster"}), (path, {"cluster_name": "notifications"})]
        with self.settings(HEALTH_CHECK={"SUBSETS": {"integrations": entries}}):
            plugins = CheckMixin().filter_plugins(subset="integrations")

        self.assertEqual(
            list(plugins), ["DjangoQClusterHealthCheck: notifications", "DjangoQClusterHealthCheck: test-cluster"]
        )


class TestDjangoQLocalHealthCheck(SimpleTestCase):
    STAT_GET_ALL = "health_check.contrib.django_q.backends.Stat.get_all"
    GETHOSTNAME = "health_check.contrib.django_q.backends.socket.gethostname"

    def test_passes_when_a_local_stat_is_fresh_and_healthy(self):
        check = DjangoQLocalHealthCheck()
        stats = [_stat(host="other-host", status="Idle"), _stat(host="me", status="Idle")]
        with patch(self.GETHOSTNAME, return_value="me"), patch(self.STAT_GET_ALL, return_value=stats):
            check.check_status()

        self.assertEqual(check.errors, [])

    def test_fails_when_no_stat_for_local_host(self):
        check = DjangoQLocalHealthCheck()
        stats = [_stat(host="other-host", status="Idle")]
        with patch(self.GETHOSTNAME, return_value="me"), patch(self.STAT_GET_ALL, return_value=stats):
            check.check_status()

        self.assertEqual(len(check.errors), 1)
        message = check.errors[0].message.lower()
        self.assertIn("no django-q local heartbeats", message)
        self.assertIn("on host me", message)

    def test_fails_when_local_stat_is_unhealthy(self):
        check = DjangoQLocalHealthCheck()
        stats = [_stat(host="me", status="Stopped"), _stat(host="other-host", status="Idle")]
        with patch(self.GETHOSTNAME, return_value="me"), patch(self.STAT_GET_ALL, return_value=stats):
            check.check_status()

        self.assertEqual(len(check.errors), 1)
        self.assertIn("'stopped'", check.errors[0].message.lower())

    def test_passes_when_a_healthy_cluster_replaced_a_stopped_one_on_the_same_host(self):
        check = DjangoQLocalHealthCheck()
        stats = [_stat(host="me", status="Stopped"), _stat(host="me", status="Idle")]
        with patch(self.GETHOSTNAME, return_value="me"), patch(self.STAT_GET_ALL, return_value=stats):
            check.check_status()

        self.assertEqual(check.errors, [])

    def test_named_cluster_has_to_be_on_the_local_host(self):
        check = DjangoQLocalHealthCheck(cluster_name="notifications")
        stats = [_stat(host="me", cluster_name="test-cluster"), _stat(host="other-host", cluster_name="notifications")]
        with patch(self.GETHOSTNAME, return_value="me"), patch(self.STAT_GET_ALL, return_value=stats):
            check.check_status()

        self.assertEqual(len(check.errors), 1)
        self.assertIn("cluster notifications on host me", check.errors[0].message)

    def test_a_local_stat_without_a_name_counts_for_the_named_cluster(self):
        check = DjangoQLocalHealthCheck(cluster_name="notifications")
        with (
            patch(self.GETHOSTNAME, return_value="me"),
            patch(self.STAT_GET_ALL, return_value=[_stat(host="me", cluster_name=None)]),
        ):
            check.check_status()

        self.assertEqual(check.errors, [])

    def test_remote_unhealthy_stats_do_not_affect_local_check(self):
        check = DjangoQLocalHealthCheck()
        stats = [_stat(host="me", status="Idle"), _stat(host="other-host", status="Stopped")]
        with patch(self.GETHOSTNAME, return_value="me"), patch(self.STAT_GET_ALL, return_value=stats):
            check.check_status()

        self.assertEqual(check.errors, [])
