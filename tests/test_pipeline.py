import unittest

from newsroom.pipeline import check_script, extractive_script


class ScriptTests(unittest.TestCase):
    def setUp(self):
        self.topics = [{'id': 't1', 'query': 'thư viện', 'risks': [], 'evidence': [
            {'id': 'P1', 'title': 'Thư viện mở hoạt động đọc sách',
             'text': 'Trong tình huống hư cấu, thư viện tổ chức hoạt động đọc sách cho 15 người đăng ký.'}]}]

    def test_extractive_script_retains_literal_source(self):
        result = check_script(extractive_script(self.topics), self.topics)
        self.assertTrue(result['passed'])
        self.assertFalse(result['facts_verified'])
        self.assertFalse(result['human_review_required'])

    def test_unknown_evidence_and_new_facts_blocked(self):
        for key, value in [('evidence_ids', ['invented']), ('narration', 'Thư viện đã nhận 100 người mới vào ngày hôm qua.')]:
            script = extractive_script(self.topics)
            script['items'][0][key] = value
            self.assertFalse(check_script(script, self.topics)['passed'])

    def test_teacher_paraphrase_requires_sentence_evidence_and_preserves_numbers(self):
        script = extractive_script(self.topics)
        text = 'Trong tình huống hư cấu, 15 người đăng ký hoạt động đọc sách tại thư viện.'
        script['items'][0]['narration'] = text
        support = [{'topic_id': 't1', 'claim': text, 'evidence_id': 'P1',
                    'quote': self.topics[0]['evidence'][0]['text']}]
        self.assertTrue(check_script(script, self.topics, support)['passed'])
        script['items'][0]['narration'] = text.replace('15', '100')
        support[0]['claim'] = script['items'][0]['narration']
        self.assertFalse(check_script(script, self.topics, support)['passed'])

    def test_unrelated_or_incomplete_teacher_support_is_rejected(self):
        script = extractive_script(self.topics)
        text = 'Thư viện đã tổ chức hoạt động đọc sách cho người đăng ký. Khu vườn bị đóng cửa.'
        script['items'][0]['narration'] = text
        support = [{'topic_id': 't1', 'claim': text.split('. ')[0] + '.', 'evidence_id': 'P1',
                    'quote': self.topics[0]['evidence'][0]['text']}]
        self.assertFalse(check_script(script, self.topics, support)['passed'])

    def test_generated_mixed_language_name_not_in_source_is_rejected(self):
        script = extractive_script(self.topics)
        text = 'Trong tình huống hư cấu, thư viện tổ chức đọc sách nhanhVictorian cho 15 người đăng ký.'
        script['items'][0]['narration'] = text
        claims = [{'topic_id': 't1', 'claim': text, 'evidence_id': 'P1',
                   'quote': self.topics[0]['evidence'][0]['text']}]
        self.assertFalse(check_script(script, self.topics, claims)['passed'])

    def test_model_cannot_self_approve_or_add_claims_in_intro(self):
        script = extractive_script(self.topics)
        script['intro'] = 'Tin đã được kiểm chứng tuyệt đối.'
        self.assertFalse(check_script(script, self.topics)['passed'])
        script = extractive_script(self.topics)
        script['approved'] = True
        self.assertFalse(check_script(script, self.topics)['passed'])

    def test_wrong_topic_and_unsupported_headline_rejected(self):
        script = extractive_script(self.topics)
        script['items'][0]['topic_id'] = 'other'
        self.assertFalse(check_script(script, self.topics)['passed'])
        script = extractive_script(self.topics)
        script['items'][0]['headline'] = 'Giảm chi phí 50 phần trăm'
        self.assertFalse(check_script(script, self.topics)['passed'])


if __name__ == '__main__':
    unittest.main()
