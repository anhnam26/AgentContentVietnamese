"""Read-only check of every document boundary and ID in the final corpus."""
import json
from pathlib import Path
import numpy as np
import pyarrow.parquet as pq

ROOT = Path(r'D:\AgentContentVietnamese\DataProcessed\pretrain_ready')
OUT = Path(__file__).resolve().parent


def main():
    clean = json.loads((ROOT / 'clean/manifest.json').read_text())
    tokenizer = json.loads((ROOT / 'checkpoints/tokenizer.json').read_text())
    total = 0
    for index, source in enumerate(clean['files']):
        name = f"{source['split']}-{index:05d}"
        spec = json.loads((ROOT / 'checkpoints' / (name + '.json')).read_text())
        rows = pq.read_table(ROOT / spec['documents_file']).to_pydict()
        clean_ids = pq.read_table(ROOT / source['path'], columns=['id']).column('id').to_pylist()
        assert rows['id'] == clean_ids, f'{name}: document ID/order mismatch'
        starts = np.asarray(rows['start'], dtype=np.int64)
        ends = np.asarray(rows['end'], dtype=np.int64)
        assert len(starts) == spec['documents'], f'{name}: row count mismatch'
        assert starts[0] == 0 and ends[-1] == spec['tokens'], f'{name}: outer boundary mismatch'
        assert np.all(starts < ends) and np.array_equal(starts[1:], ends[:-1]), f'{name}: gap/overlap'
        tokens = np.memmap(ROOT / spec['file'], mode='r', dtype=spec['dtype'])
        try:
            assert np.all(tokens[ends - 1] == tokenizer['eos_id']), f'{name}: missing EOS'
            assert np.all(tokens[spec['tokens']:] == tokenizer['pad_id']), f'{name}: invalid padding'
        finally:
            tokens._mmap.close()
        total += len(starts)
        print(f'{name}: {len(starts)} document IDs and offsets verified', flush=True)
    result = dict(passed=True, shards=len(clean['files']), documents=total,
                  checks=['all document IDs and order', 'all offsets contiguous and bounded',
                          'all EOS boundaries', 'all trailing padding'])
    (OUT / 'all_offsets.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
