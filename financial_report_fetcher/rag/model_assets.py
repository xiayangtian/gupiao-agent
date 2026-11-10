"""Explicit network preparation and offline verification for fixed Qwen weights."""
import hashlib
from pathlib import Path
from .qwen_embedding import MODEL_ID, MODEL_REVISION

WEIGHT_SHA256 = '0437e45c94563b09e13cb7a64478fc406947a93cb34a7e05870fc8dcd48e23fd'
WEIGHT_SIZE = 1191586416
TOKENIZER_SHA256 = 'def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a'
FILE_GIT_BLOBS = {
    '1_Pooling/config.json': 'b6291baabbc39f9792d6759883a47d7d5bd0fbcf',
    'config.json': 'cef2749ee93607b8f9a58ec72f4f6bfaf874e71d',
    'config_sentence_transformers.json': '76aef3ade63553ebb698fe3c2a3264040ed093f8',
    'merges.txt': '31349551d90c7606f325fe0f11bbb8bd5fa0d7c7',
    'modules.json': '952a9b81c0bfd99800fabf352f69c7ccd46c5e43',
    'tokenizer_config.json': '7345216a0785dc7086e8c245b2a9d3896ce2b756',
    'vocab.json': '4783fe10ac3adce15ac8f358ef5462739852c569',
}
REQUIRED_FILES = ('model.safetensors', 'config.json', 'modules.json', '1_Pooling/config.json',
                  'tokenizer.json', 'tokenizer_config.json', 'vocab.json', 'merges.txt',
                  'config_sentence_transformers.json')


def verify_qwen_model(path: str) -> bool:
    root = Path(path)
    if any(not (root / name).is_file() for name in REQUIRED_FILES):
        raise ValueError('model assets incomplete')
    weight = root / 'model.safetensors'
    if weight.stat().st_size != WEIGHT_SIZE:
        raise ValueError('model weight size mismatch')
    digest = hashlib.sha256()
    with weight.open('rb') as file:
        for block in iter(lambda: file.read(1024 * 1024), b''):
            digest.update(block)
    if digest.hexdigest() != WEIGHT_SHA256:
        raise ValueError('model weight checksum mismatch')
    tokenizer = (root / 'tokenizer.json').read_bytes()
    if hashlib.sha256(tokenizer).hexdigest() != TOKENIZER_SHA256:
        raise ValueError('model tokenizer checksum mismatch')
    for name, expected in FILE_GIT_BLOBS.items():
        data = (root / name).read_bytes()
        actual = hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()
        if actual != expected:
            raise ValueError('model configuration checksum mismatch')
    return True


def prepare_qwen_model(cache_dir: str, *, downloader=None) -> str:
    """Only explicit CLI preparation may perform network I/O."""
    cache = Path(cache_dir).resolve()
    if downloader is None:
        from huggingface_hub import snapshot_download
        downloader = snapshot_download
    path = Path(downloader(repo_id=MODEL_ID, revision=MODEL_REVISION, cache_dir=str(cache),
                           allow_patterns=['*.json', '*.txt', '*.safetensors'], max_workers=2)).resolve()
    if not path.is_relative_to(cache):
        raise ValueError('model cache path mismatch')
    verify_qwen_model(str(path))
    return str(path)
