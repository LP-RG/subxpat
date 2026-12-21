#!/usr/bin/env python3
"""
Stage or verify the EPFL combinational benchmark suite under `benchmarks/epfl/`.

The suite is vendored as the upstream Verilog netlists, byte-identical, with the
only change being the file name: `<name>_i<inputs>_o<outputs>.v`.  The `_o<N>`
suffix is not cosmetic -- `Specifications.__post_init__` derives the number of
circuit outputs from it and refuses to run a benchmark whose name does not carry
it.

Usage
---
    python3 benchmarks/epfl/stage.py            # verify the vendored tree (no network)
    python3 benchmarks/epfl/stage.py --fetch    # re-download the pinned commit and re-stage

`--fetch` needs network access and `git`/`tar`; both modes need `yosys` (found in
`.deps/bin` first, then `PATH`, like `sxpat/utils/tools.py`), because the port
counts in the file names are read from the netlist, not from a hard-coded table.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

UPSTREAM = 'https://github.com/lsils/benchmarks'
COMMIT = '82d8cc6910419298e713a46644ed59fd3df53038'
TARBALL = f'{UPSTREAM}/archive/{COMMIT}.tar.gz'
DIRECTORIES = ('arithmetic', 'random_control')

HERE = os.path.dirname(os.path.abspath(__file__))
SUMS = os.path.join(HERE, 'SHA256SUMS')


def repo_root() -> str:
    return os.path.abspath(os.path.join(HERE, '..', '..'))


def yosys() -> str:
    for candidate in (os.path.join(repo_root(), '.deps', 'bin', 'yosys'), shutil.which('yosys')):
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    sys.exit('error: yosys not found in .deps/bin or PATH (run `make setup`)')


def sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def top_module(path: str) -> str:
    with open(path) as handle:
        for line in handle:
            parts = line.split()
            if len(parts) >= 2 and parts[0] == 'module':
                return parts[1].split('(')[0]
    raise RuntimeError(f'no module declaration in {path}')


def port_counts(path: str) -> tuple[int, int]:
    """(inputs, outputs) in bits, as yosys sees them."""
    top = top_module(path)
    with tempfile.TemporaryDirectory() as tmp:
        netlist = os.path.join(tmp, 'netlist.json')
        subprocess.run(
            [yosys(), '-q', '-p', f'read_verilog {path}; hierarchy -top {top}; write_json {netlist}'],
            check=True, capture_output=True, text=True,
        )
        with open(netlist) as handle:
            ports = json.load(handle)['modules'][top]['ports']
    ins = sum(len(port['bits']) for port in ports.values() if port['direction'] == 'input')
    outs = sum(len(port['bits']) for port in ports.values() if port['direction'] == 'output')
    return ins, outs


def expected() -> dict[str, str]:
    """upstream-relative path -> upstream sha256"""
    table = {}
    with open(SUMS) as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            digest, path = line.split()
            table[path] = digest
    return table


def staged_name(source: str, path: str) -> str:
    ins, outs = port_counts(path)
    stem = os.path.basename(source)[:-len('.v')]
    return f'{stem}_i{ins}_o{outs}.v'


def verify() -> int:
    failures = 0
    for source, digest in sorted(expected().items()):
        directory, name = source.split('/')
        stem = name[:-len('.v')]
        candidates = [f for f in os.listdir(os.path.join(HERE, directory)) if f.startswith(stem + '_i')]
        if len(candidates) != 1:
            print(f'FAIL {source}: expected exactly one staged copy, found {candidates}')
            failures += 1
            continue
        path = os.path.join(HERE, directory, candidates[0])
        if sha256(path) != digest:
            print(f'FAIL {source}: content differs from upstream {COMMIT}')
            failures += 1
            continue
        if candidates[0] != staged_name(source, path):
            print(f'FAIL {source}: staged as {candidates[0]}, port counts say {staged_name(source, path)}')
            failures += 1
            continue
        print(f'ok   {directory}/{candidates[0]}')
    print(f'\n{len(expected()) - failures}/{len(expected())} benchmarks verified against {UPSTREAM}@{COMMIT[:8]}')
    return 1 if failures else 0


def fetch() -> int:
    workdir = tempfile.mkdtemp(prefix='epfl-bench-')
    try:
        archive = os.path.join(workdir, 'benchmarks.tar.gz')
        print(f'downloading {TARBALL}')
        urllib.request.urlretrieve(TARBALL, archive)
        with tarfile.open(archive) as tar:
            tar.extractall(workdir, filter='data')
        root = os.path.join(workdir, f'benchmarks-{COMMIT}')
        for source, digest in sorted(expected().items()):
            upstream = os.path.join(root, source)
            if sha256(upstream) != digest:
                print(f'FAIL {source}: downloaded content does not match SHA256SUMS')
                return 1
            directory = os.path.join(HERE, source.split('/')[0])
            os.makedirs(directory, exist_ok=True)
            for stale in os.listdir(directory):
                if stale.startswith(os.path.basename(source)[:-2] + '_i'):
                    os.remove(os.path.join(directory, stale))
            target = os.path.join(directory, staged_name(source, upstream))
            shutil.copyfile(upstream, target)
            print(f'staged {source} -> {os.path.relpath(target, HERE)}')
        shutil.copyfile(os.path.join(root, 'LICENSE'), os.path.join(HERE, 'LICENSE'))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return verify()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--fetch', action='store_true', help='re-download the pinned upstream commit and re-stage')
    arguments = parser.parse_args()
    return fetch() if arguments.fetch else verify()


if __name__ == '__main__':
    sys.exit(main())
