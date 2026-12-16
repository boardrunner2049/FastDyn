import binascii
from pathlib import Path
import struct
import subprocess
import sys


GENERATOR = Path(__file__).resolve().parents[1] / 'firmware/compute/gen_inputs.py'


def test_cold_capture_preserves_training_stream_and_recomputes_header(tmp_path):
    frame = tmp_path / 'frame.bin'
    subprocess.run([sys.executable, GENERATOR, '--capture-coverage-input', frame], check=True)
    coverage = frame.read_bytes()[32:]
    original = b'\xa5\x5a\xff'  # The Compute corpus deliberately includes damaged frames.
    train = tmp_path / 'train.bin'
    header = struct.pack('<7I', 0x49434446, 1, len(original), 14, 101, 17, binascii.crc32(original))
    train.write_bytes(header + struct.pack('<I', binascii.crc32(header)) + original)
    output = tmp_path / 'capture.bin'
    cmd = [sys.executable, GENERATOR, '--capture-coverage-input', output, '--training-input', train]
    subprocess.run(cmd, check=True)
    data = output.read_bytes()
    assert data[32:] == coverage + original
    assert struct.unpack('<8I', data[:32]) == (0x49434446, 1, len(data) - 32, 14, 101, 18,
                                              binascii.crc32(data[32:]), binascii.crc32(data[:28]))
    train.write_bytes(train.read_bytes()[:-1])
    assert subprocess.run(cmd, capture_output=True).returncode != 0
    assert output.read_bytes() == data
