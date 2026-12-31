from django.test import SimpleTestCase
from rest_framework.exceptions import ValidationError
from .production_workflow import validate_client_details


class ClientJobDetailsTests(SimpleTestCase):
    def test_valid_document_details(self):
        details = {'batchLot': 'LOT-1', 'preparedDate': '2026-12-21', 'costCurrency': 'UGX',
                   'costBreakdown': {'raw': {'material': '100', 'labour': '0', 'remarks': 'Planned'}}}
        self.assertEqual(validate_client_details(details), details)

    def test_invalid_fields_and_costs(self):
        for details in ({'unknown': 'x'}, {'preparedDate': 'invalid'},
                        {'costCurrency': 'UGX', 'costBreakdown': {'raw': {'power': '-1'}}},
                        {'costBreakdown': {'raw': {'material': '1'}}}):
            with self.subTest(details=details), self.assertRaises(ValidationError):
                validate_client_details(details)
