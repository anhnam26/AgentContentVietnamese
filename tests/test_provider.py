import json
from pathlib import Path
import tempfile
import unittest

import httpx

from newsroom.provider import FreeOpenRouter, ProviderError, is_free_model
from newsroom.settings import Settings
from newsroom.store import Store


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.settings = Settings(root=self.root, api_key='test-only')
        self.store = Store(self.settings.database)
        self.posts = 0

    def client(self, behavior='ok'):
        def handle(request):
            if request.url.path.endswith('/models'):
                return httpx.Response(200, json={'data': [{'id': self.settings.selected_model,
                    'pricing': {'prompt': '0', 'completion': '0'}, 'supported_parameters': []}]})
            self.posts += 1
            payload = json.loads(request.content)
            self.assertEqual(payload['provider']['max_price'], {'prompt': 0, 'completion': 0})
            if behavior == 'timeout':
                raise httpx.ReadTimeout('synthetic timeout')
            if behavior == 'server_error':
                return httpx.Response(502, json={'error': 'ambiguous gateway'})
            return httpx.Response(200, json={'id': 'fake-id', 'model': payload['model'],
                'usage': {'cost': 0}, 'choices': [{'message': {'content': '{"ok":true}'}}]})
        return FreeOpenRouter(self.settings, self.store,
                             httpx.Client(base_url='https://openrouter.ai/api/v1', transport=httpx.MockTransport(handle)))

    def test_paid_or_missing_prices_rejected(self):
        self.assertFalse(is_free_model({'id': 'vendor/model', 'pricing': {'prompt': 0, 'completion': 0}}))
        self.assertFalse(is_free_model({'id': 'vendor/model:free', 'pricing': {'prompt': '0.01', 'completion': 0}}))
        self.assertFalse(is_free_model({'id': 'vendor/model:free', 'pricing': {}}))
        with self.assertRaises(ProviderError):
            self.client().complete([], model='vendor/paid')
        self.assertEqual(self.posts, 0)

    def test_any_nonzero_price_dimension_is_rejected(self):
        self.assertFalse(is_free_model({'id': 'vendor/model:free', 'pricing': {
            'prompt': '0', 'completion': '0', 'web_search': '0.01'}}))
        self.assertFalse(is_free_model({'id': 'vendor/model:free', 'pricing': {
            'prompt': '0', 'completion': '0', 'audio': None}}))

    def test_only_matching_documented_provider_policy_enters_training_receipt(self):
        folder = self.root / 'configs'
        folder.mkdir()
        policy = {'permission': 'explicit_training_permission', 'reference': 'https://example.org/terms',
                  'verified_at': '2026-10-20', 'model': self.settings.selected_model,
                  'provider': 'TestProvider'}
        (folder / 'provider_policies.json').write_text(json.dumps({self.settings.selected_model: policy}))
        client = self.client()
        # No attested provider in the reply: model-level permission must not leak across providers.
        result = client.complete([{'role': 'user', 'content': 'policy fixture'}])
        self.assertNotIn('training_terms', result)
        self.assertEqual(client.training_terms(self.settings.selected_model, 'TestProvider'), policy)
        self.assertIsNone(client.training_terms(self.settings.selected_model, 'OtherProvider'))

    def test_cache_prevents_duplicate_post_and_contains_no_secret(self):
        client = self.client()
        first = client.complete([{'role': 'user', 'content': 'Xin chào'}])
        second = client.complete([{'role': 'user', 'content': 'Xin chào'}])
        self.assertEqual(first['id'], second['id'])
        self.assertTrue(second['cached'])
        self.assertEqual(self.posts, 1)
        self.assertNotIn('test-only', self.store.query('SELECT intent FROM provider_requests')[0]['intent'])

    def test_ambiguous_timeout_is_never_resent(self):
        client = self.client('timeout')
        for _ in range(2):
            with self.assertRaises(ProviderError):
                client.complete([{'role': 'user', 'content': 'x'}])
        self.assertEqual(self.posts, 1)
        self.assertEqual(self.store.query('SELECT status FROM provider_requests')[0]['status'], 'ambiguous')

    def test_backup_is_valid_sqlite(self):
        result = self.store.backup()
        self.assertTrue(Path(result['file']).is_file())
        self.assertEqual(len(result['sha256']), 64)

    def test_gateway_error_is_not_resent(self):
        client = self.client('server_error')
        for _ in range(2):
            with self.assertRaises(ProviderError):
                client.complete([{'role': 'user', 'content': 'gateway-test'}])
        self.assertEqual(self.posts, 1)

    def test_request_budget_stops_additional_calls(self):
        self.settings.max_daily_requests = 1
        client = self.client()
        client.complete([{'role': 'user', 'content': 'first'}])
        with self.assertRaisesRegex(ProviderError, 'ngân sách'):
            client.complete([{'role': 'user', 'content': 'second'}])
        self.assertEqual(self.posts, 1)


if __name__ == '__main__':
    unittest.main()
