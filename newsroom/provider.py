"""Zero-price OpenRouter requests with immutable intent and no ambiguous POST retry."""
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
import json
import re
import threading
import time
import uuid

import httpx

from .store import digest, encoded, now


class ProviderError(RuntimeError):
    pass


def is_free_model(model):
    if not model.get('id', '').endswith(':free'):
        return False
    prices = model.get('pricing', {})
    try:
        return all(Decimal(str(prices.get(k, '1'))) == 0 for k in ('prompt', 'completion')) and all(
            Decimal(str(v)) == 0 for v in prices.values())
    except (InvalidOperation, TypeError, ValueError):
        return False


def parse_json(text):
    value = text.strip()
    if value.startswith('```'):
        value = re.sub(r'^```(?:json)?\s*|\s*```$', '', value)
    obj = json.loads(value)
    if not isinstance(obj, dict):
        raise ValueError('Model phải trả một JSON object')
    return obj


class FreeOpenRouter:
    def __init__(self, settings, store, client=None):
        self.settings, self.store = settings, store
        self.client = client or httpx.Client(base_url='https://openrouter.ai/api/v1',
                                            timeout=httpx.Timeout(150, connect=20), trust_env=False)
        self.lock = threading.Lock()

    def training_terms(self, model, provider):
        path = self.settings.root / 'configs/provider_policies.json'
        if not path.is_file() or not provider:
            return None
        policy = json.loads(path.read_text(encoding='utf-8-sig')).get(model, {})
        if (policy.get('permission') == 'explicit_training_permission'
                and policy.get('model') == model and policy.get('provider') == provider
                and policy.get('reference') and policy.get('verified_at')):
            return policy
        return None

    def catalog(self):
        try:
            response = self.client.get('/models')
            response.raise_for_status()
            return [m for m in response.json()['data'] if is_free_model(m)
                    and 'text' in m.get('architecture', {}).get('output_modalities', ['text'])]
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise ProviderError('Không đọc được danh mục model miễn phí OpenRouter') from exc

    def complete(self, messages, *, model=None, max_tokens=2400):
        if not self.settings.api_key:
            raise ProviderError('Thiếu OPENROUTER_API_KEY trong .env (cũng hỗ trợ tên API)')
        model = model or self.settings.selected_model
        if not model.endswith(':free'):
            raise ProviderError('Chặn model trả phí')
        if not 1 <= max_tokens <= 6000:
            raise ValueError('Giới hạn token không hợp lệ')
        payload = {'model': model, 'messages': messages, 'max_tokens': max_tokens, 'temperature': 0.2,
                   'provider': {'max_price': {'prompt': 0, 'completion': 0}},
                   'reasoning': {'effort': 'none'}}
        cache_key = digest(payload)
        with self.lock:
            old = self.store.query('SELECT * FROM provider_requests WHERE cache_key=? ORDER BY created_at DESC,rowid DESC LIMIT 1', (cache_key,))
            if old and old[0]['status'] == 'completed':
                return json.loads(old[0]['response']) | {'cached': True}
            if old and old[0]['status'] in ('intent', 'ambiguous'):
                raise ProviderError('Request trước chưa rõ kết quả; đã chặn gửi lặp. Xem nhật ký API để đối soát.')
            catalog = {m['id']: m for m in self.catalog()}
            if model not in catalog:
                raise ProviderError('Model đã chọn không còn miễn phí/khả dụng. Hãy chọn :free trong cấu hình.')
            supported = catalog[model].get('supported_parameters', [])
            if 'reasoning' not in supported and 'reasoning_effort' not in supported:
                payload.pop('reasoning', None)
            # Cache identity deliberately includes the requested policy, not changing provider metadata.
            local_start = datetime.fromisoformat(now()).astimezone(timezone(timedelta(hours=7))).replace(hour=0, minute=0, second=0, microsecond=0)
            start = local_start.astimezone(timezone.utc).isoformat(timespec='seconds')
            end = (local_start + timedelta(days=1)).astimezone(timezone.utc).isoformat(timespec='seconds')
            budget = self.store.query('SELECT count(*) AS n FROM provider_requests WHERE created_at>=? AND created_at<?', (start, end))[0]['n']
            if budget >= self.settings.max_daily_requests:
                raise ProviderError('Đã đạt ngân sách số request miễn phí trong ngày')
            request_id = uuid.uuid4().hex
            stamp = now()
            self.store.execute('INSERT INTO provider_requests VALUES(?,?,?,?,?,?,?,?,?)',
                               (request_id, cache_key, model, 'intent', encoded(payload), None, None, stamp, stamp))
            try:
                started = time.monotonic()
                with self.client.stream('POST', '/chat/completions', json=payload,
                                        headers={'Authorization': 'Bearer ' + self.settings.api_key,
                                                 'X-Title': 'Vietnamese Local Newsroom'}) as streamed:
                    chunks, size = [], 0
                    for chunk in streamed.iter_bytes():
                        size += len(chunk)
                        if time.monotonic() - started > 180 or size > 4_000_000:
                            raise httpx.ReadTimeout('Completion exceeded bounded response budget')
                        chunks.append(chunk)
                    response = httpx.Response(streamed.status_code, content=b''.join(chunks))
            except httpx.HTTPError as exc:
                self._finish(request_id, 'ambiguous', error='Network interruption; no automatic resend')
                raise ProviderError('Kết nối API gián đoạn; request có thể đã được nhận. Không tự gửi lại.') from exc
            if response.status_code != 200:
                # Do not copy provider error bodies: they can echo user input or credentials.
                status = 'failed' if response.status_code in (400, 401, 402, 403, 404, 409, 422, 429) else 'ambiguous'
                self._finish(request_id, status, error=f'HTTP {response.status_code}')
                raise ProviderError(f'OpenRouter HTTP {response.status_code}; không chuyển sang model trả phí')
            try:
                raw = response.json()
                actual = raw.get('model', '')
                if actual != model and actual != model.removesuffix(':free'):
                    raise ValueError('Unexpected model identity')
                if Decimal(str(raw.get('usage', {}).get('cost', 0) or 0)) != 0:
                    raise ValueError('Unexpected nonzero cost')
                text = raw['choices'][0]['message']['content']
                result = {'id': raw.get('id'), 'model': model, 'actual_model': actual,
                          'usage': raw.get('usage', {}), 'text': text, 'cached': False,
                          'finish_reason': raw['choices'][0].get('finish_reason'),
                          'request_id': request_id, 'price_verified_zero': True,
                          'cost_receipt_verified_zero': raw.get('usage', {}).get('cost') is not None,
                          'catalog_check': {'id': model, 'pricing': catalog[model]['pricing'], 'checked_at': stamp}}
                result['provider'] = raw.get('provider')
                terms = self.training_terms(model, raw.get('provider'))
                if terms:
                    result['training_terms'] = terms
                self._finish(request_id, 'completed', result)
                return result
            except (KeyError, IndexError, TypeError, ValueError, InvalidOperation) as exc:
                self._finish(request_id, 'ambiguous', error='Invalid response or model/cost mismatch; manual reconciliation required')
                raise ProviderError('Phản hồi API không hợp lệ; xem nhật ký, không tự gửi lại') from exc

    def _finish(self, identifier, status, response=None, error=None):
        self.store.execute('UPDATE provider_requests SET status=?,response=?,error=?,updated_at=? WHERE id=?',
                           (status, encoded(response) if response else None, error, now(), identifier))
