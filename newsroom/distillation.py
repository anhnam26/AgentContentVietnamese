"""Interactive text distillation with checkpointed training and replay."""
from difflib import SequenceMatcher
import json
import uuid

from .store import encoded, now


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix('.tmp')
    pending.write_text(encoded(value), encoding='utf-8')
    pending.replace(path)



class PromptTeacher:
    """Train a dedicated prompt adapter from text responses, with local replay."""

    def __init__(self, settings, provider, device):
        from .student import load_adapter, load_student
        self.settings = settings
        self.provider = provider
        self.directory = settings.output / 'prompt_distillation'
        self.model, self.tokenizer = load_student(device)
        self.registry = self.directory / 'current.json'
        if self.registry.is_file():
            load_adapter(self.model, json.loads(self.registry.read_text(encoding='utf-8')), settings.root)

    @staticmethod
    def _prompt(text):
        return f'Câu hỏi: {text}\nTrả lời:'

    def answer(self, text):
        from .student import generate_completion
        return generate_completion(self.model, self.tokenizer, self._prompt(text), 256)

    def teach(self, text, log):
        from .student import MODEL_SHA, load_adapter, sha256
        from .training import tune

        context = 512
        teacher = self.settings.selected_model
        prompt = self._prompt(text)
        prompt_tokens = len(self.tokenizer.encode(prompt, out_type=int))
        if prompt_tokens > 256:
            raise ValueError('Prompt vượt 256 token của model 110M')
        log(f'Đang gọi teacher {teacher} qua OpenRouter…')
        response = self.provider.complete([
            {'role': 'system', 'content': 'Trả lời trực tiếp bằng tiếng Việt. Viết ngắn gọn trong tối đa ba câu.'},
            {'role': 'user', 'content': text},
        ], model=teacher, max_tokens=180)
        answer = response.get('text')
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError('Teacher trả lời rỗng')
        answer = answer.strip()
        log(f'Teacher trả lời\n{answer}')
        if response.get('finish_reason') == 'length' or prompt_tokens + len(self.tokenizer.encode(answer)) > context:
            raise ValueError('Câu trả lời teacher bị cắt hoặc vượt ngữ cảnh huấn luyện')

        turn = self.directory / 'turns' / uuid.uuid4().hex
        identifier = turn.name
        sample = dict(id=identifier, group_id=identifier, original=text, prompt=prompt, revised=answer,
                      evidence=[{'text': text}], training_eligible=True,
                      api_terms='user_authorized_local_distillation', source_rights='user_authorized_local_distillation',
                      provenance={'origin': 'interactive_prompt_distillation', 'teacher_model': teacher,
                                  'teacher_request_id': response['request_id'], 'created_at': now()})
        _write_json(turn / 'sample.json', sample)
        history = sorted(turn.parent.glob('*/sample.json'), key=lambda path: path.stat().st_mtime_ns, reverse=True)
        rows = {text: sample}
        for path in history:
            if len(rows) == 16:
                break
            old = json.loads(path.read_text(encoding='utf-8'))
            rows.setdefault(old['original'], old)

        log('Đang cho model 110M trả lời trước khi học…')
        before = self.answer(text)
        log(f'Model 110M trước khi học\n{before or "[Không sinh văn bản]"}')
        log(f'Đang fine-tune khối cuối với {len(rows)} cặp prompt–đáp án…')
        report = tune(self.model, self.tokenizer, list(rows.values()), epochs=5, context=context,
                      lr=0.0005, output=turn / 'adapter',
                      progress=lambda stage, _: log(stage))
        weights = turn / 'adapter/last.safetensors'
        candidate = dict(path=str(weights.relative_to(self.settings.root)), sha256=sha256(weights),
                         base_model_sha256=MODEL_SHA)
        load_adapter(self.model, candidate, self.settings.root)
        after = self.answer(text)
        log(f'Model 110M sau khi học\n{after or "[Không sinh văn bản]"}')
        similarity = {phase: SequenceMatcher(None, answer, output, autojunk=False).ratio()
                      for phase, output in [('before', before), ('after', after)]}
        _write_json(turn / 'report.json', dict(teacher=answer, before=before, after=after,
                                              similarity=similarity, training=report, checkpoint=candidate))
        _write_json(self.registry, candidate)
        log(f"Độ giống văn bản trên prompt vừa học {similarity['before']:.0%} → {similarity['after']:.0%}")
        log(f'Đã lưu báo cáo tại {turn / "report.json"}')
