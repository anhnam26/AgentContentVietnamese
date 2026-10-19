"""Prepare and verify a local draft, showing persistent job progress."""
import argparse
import sys
import time

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reuse-sources', action='store_true', help='Use existing fresh source evidence')
    args = parser.parse_args()
    with httpx.Client(base_url='http://127.0.0.1:8765', timeout=20, trust_env=False) as client:
        response = client.post('/api/prepare', json={'refresh': not args.reuse_sources, 'max_topics': 3})
        response.raise_for_status()
        identifier = response.json()['job_id']
        print('Tác vụ:', identifier, flush=True)
        previous = ''
        while True:
            response = client.get('/api/jobs/' + identifier)
            response.raise_for_status()
            job = response.json()
            message = f"{job['status']} | {job['stage']} | {job['progress']}%"
            if message != previous:
                print(message, flush=True)
                previous = message
            if job['status'] == 'completed':
                result = job['result']
                print('Kết quả:', 'http://127.0.0.1:8765' + result.get('video_url', '/'))
                if result.get('media_error'):
                    print('Văn bản đã lưu; video chưa tạo được:', result['media_error'])
                print('Mở ứng dụng để xem văn bản và tải tệp.')
                return 0
            if job['status'] in ('failed', 'interrupted'):
                print(job['error'], file=sys.stderr)
                return 1
            time.sleep(2)


if __name__ == '__main__':
    raise SystemExit(main())
