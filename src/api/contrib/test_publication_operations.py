"""Deployment drain checks must observe durable work without starting it."""
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from .models import Publication


class PublicationOperationsTests(TestCase):
    url = '/contrib/operations/publications'
    credential = 'Bearer contribution-service-tests-only'

    def test_counts_durable_nonterminal_work_without_mutating_or_scheduling(self):
        for status in ('pending', 'completed', 'failed', 'unknown'):
            Publication.objects.create(
                key='drain-' + status, payload_hash='a' * 64,
                changeset={'updates': [], 'deletions': []}, status=status,
            )
        before = list(Publication.objects.order_by('key').values())
        with patch('contrib.publication.schedule_publication') as schedule:
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(self.url, HTTP_AUTHORIZATION=self.credential)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'pending': 2})
        self.assertEqual(response['Cache-Control'], 'no-store')
        schedule.assert_not_called()
        self.assertEqual(len(queries), 1)
        self.assertTrue(queries[0]['sql'].lstrip().upper().startswith('SELECT'))
        self.assertEqual(list(Publication.objects.order_by('key').values()), before)

    def test_empty_ledger_is_drained(self):
        response = self.client.get(self.url, HTTP_AUTHORIZATION=self.credential)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'pending': 0})

    def test_anonymous_browser_and_incorrect_credentials_are_rejected_before_query(self):
        for token in ('', 'Token browser-token', 'Bearer incorrect'):
            with self.subTest(token=token), self.assertNumQueries(0):
                response = self.client.get(self.url, HTTP_AUTHORIZATION=token)
            self.assertEqual(response.status_code, 401)

    def test_service_must_be_configured(self):
        with self.settings(CONTRIB_SERVICE_TOKEN=''), self.assertNumQueries(0):
            response = self.client.get(self.url, HTTP_AUTHORIZATION=self.credential)
        self.assertEqual(response.status_code, 503)

    def test_writes_are_not_supported(self):
        with self.assertNumQueries(0):
            response = self.client.post(self.url, {}, HTTP_AUTHORIZATION=self.credential)
        self.assertEqual(response.status_code, 405)
