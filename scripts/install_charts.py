#!/usr/bin/env python3
"""Provision and verify Apache ECharts 5.5.0 before report generation, never at runtime."""
import argparse
import hashlib
import io
import sys
import tarfile
import urllib.request
from pathlib import Path

from common import ROOT

FILES = {
    'echarts.min.js': ('dist/echarts.min.js', '42f8329d989b6f6539dd2b15bbdf0d82025762ac112fbb60dc57b27d7bcf3946'),
    'LICENSE.echarts.txt': ('LICENSE', '634293835b43a6dd2094fa39182a3d9a6b9ca43b7fdb9ac354e8037af2a3093a'),
    'NOTICE.echarts.txt': ('NOTICE', 'fa99ac3af859d0e13166906dc53a73ad34a08898da7e8ae83407275496e9e30c'),
}
URL = 'https://registry.npmjs.org/echarts/-/echarts-5.5.0.tgz'


def provision(src=None):
    destination = ROOT / 'assets/vendor'
    if src:
        files = {name:(src / name).read_bytes() for name in FILES}
    else:
        with urllib.request.urlopen(URL, timeout=60) as response:
            packed = response.read(32 * 1024 * 1024 + 1)
        if len(packed) > 32 * 1024 * 1024:
            raise ValueError('unexpected archive size')
        with tarfile.open(fileobj=io.BytesIO(packed), mode='r:gz') as tar:
            files = {name:tar.extractfile('package/' + member).read() for name,(member,_) in FILES.items()}
    if any(hashlib.sha256(data).hexdigest() != FILES[name][1] for name,data in files.items()):
        raise ValueError('unexpected component digest')
    destination.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        target = destination / name
        if not target.is_file() or target.read_bytes() != data:
            target.write_bytes(data)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description='安装固定哈希的离线 ECharts 5.5.0 与许可证')
    p.add_argument('--from-dir', type=Path, help='可信离线分发目录（含 echarts.min.js 及 LICENSE/NOTICE.echarts.txt）')
    try:
        provision(p.parse_args().from_dir)
        print('ECharts 5.5.0：三个发行文件校验通过；报告生成及查看不访问 CDN。')
    except (OSError, ValueError, KeyError, tarfile.TarError):
        sys.exit('ECharts 安装失败，请检查离线文件版本、网络或发行包哈希。')
