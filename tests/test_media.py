import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from newsroom import media


class CaptionTests(unittest.TestCase):
    def test_cues_cover_segment_exactly_and_preserve_vietnamese(self):
        text = 'Tiếng Việt có dấu cần hiển thị rõ ràng trong bản tin hôm nay và ngày mai.'
        cues = media.caption_cues(text, 1.23, 7.891)
        self.assertEqual(' '.join(c['text'] for c in cues), text)
        self.assertEqual(cues[0]['start'], 1.23)
        self.assertAlmostEqual(cues[-1]['end'], 9.121)
        for before, after in zip(cues, cues[1:]):
            self.assertEqual(before['end'], after['start'])
        self.assertTrue(all(c['end'] > c['start'] for c in cues))

    def test_timestamp_rollover(self):
        self.assertEqual(media._stamp(59.9999), '00:01:00,000')
        self.assertEqual(media._stamp(3599.9999, True), '1:00:00.00')

    def test_silence_is_rejected_after_decode(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'silence.wav'
            with wave.open(str(path), 'wb') as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(16000)
                output.writeframes(b'\x00'*32000)
            with self.assertRaisesRegex(ValueError, 'silent'):
                media.audio_duration(path)

    def test_cache_corruption_is_not_silently_reused(self):
        import hashlib
        text = 'Xin chào'
        key = hashlib.sha256(('vi-VN-HoaiMyNeural|v1|'+text).encode()).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder)
            (cache/(key+'.wav')).write_bytes(b'corrupt')
            (cache/(key+'.json')).write_text(json.dumps({'sha256':'different'}))
            with self.assertRaisesRegex(ValueError, 'checksum'):
                media._speech(text, cache)

    def test_missing_service_and_fallback_produces_actionable_error(self):
        async def fail(*args):
            raise ConnectionError('offline')
        with tempfile.TemporaryDirectory() as folder, patch.object(media.edge_tts.Communicate, 'save', fail), patch.object(media, '_local_executable', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'No silent fallback'):
                media._speech('Xin chào', Path(folder))

    def test_empty_script_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, 'nonempty'):
                media.render_video({}, Path(folder))


if __name__ == '__main__':
    unittest.main()
