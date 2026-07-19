#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Live2D Haru 模型下载工具
连接 VPN/代理后运行: python download_model.py
支持多个下载源，自动尝试
"""
import requests, os, json, shutil, sys, io
from io import BytesIO
import zipfile

if sys.stdout.encoding != 'utf-8':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

MODEL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         'lingshan_data', 'static', 'live2d', 'haru')
os.makedirs(MODEL_DIR, exist_ok=True)

REQUIRED_FILES = [
    "Haru.model3.json", "Haru.moc3", "Haru.physics3.json",
    "Haru.pose3.json", "Haru.2048/texture_00.png",
]

SOURCES = [
    ("GitHub Release 5-r.7",
     "https://github.com/Live2D/CubismSdkForWeb/releases/download/5-r.7/CubismSdkForWeb-5-r.7.zip"),
    ("GitHub develop.zip",
     "https://codeload.github.com/Live2D/CubismSdkForWeb/zip/refs/heads/develop"),
    ("npmmirror CDN",
     "https://registry.npmmirror.com/@live2d/cubism-sdk-samples/-/cubism-sdk-samples-1.0.0.tgz"),
]

def extract_haru(zip_data):
    try:
        zf = zipfile.ZipFile(BytesIO(zip_data))
        haru_files = [f for f in zf.namelist() if 'Haru' in f or 'haru' in f.lower()]
        if not haru_files:
            return False
        print(f"  找到 {len(haru_files)} 个文件")
        for f in haru_files:
            parts = f.split('/')
            haru_idx = next((i for i, p in enumerate(parts) if p.lower() == 'haru'), None)
            if haru_idx is not None:
                rel = '/'.join(parts[haru_idx:])
                target = os.path.join(MODEL_DIR, rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(f) as src, open(target, 'wb') as dst:
                    shutil.copyfileobj(src, dst)
                sz = os.path.getsize(target)
                if sz > 100:
                    print(f"    OK {rel} ({sz} bytes)")
        return os.path.exists(os.path.join(MODEL_DIR, "Haru.model3.json")) and \
               os.path.getsize(os.path.join(MODEL_DIR, "Haru.model3.json")) > 100
    except Exception as e:
        print(f"  解压错误: {e}")
        return False

def verify():
    all_ok = True
    for f in REQUIRED_FILES:
        path = os.path.join(MODEL_DIR, f)
        if os.path.exists(path) and os.path.getsize(path) > 100:
            print(f"  OK {f}")
        else:
            print(f"  MISS/CORRUPT {f}")
            all_ok = False
    return all_ok

print("=" * 60)
print("Live2D Haru 模型下载")
print("=" * 60)

for name, url in SOURCES:
    print(f"\n[{name}] {url[:80]}...")
    try:
        r = requests.get(url, timeout=120)
        if r.status_code == 200 and len(r.content) > 1000:
            print(f"  HTTP 200, {len(r.content)} bytes")
            if extract_haru(r.content):
                print(f"  -> 成功!")
                break
        else:
            print(f"  HTTP {r.status_code}")
    except Exception as e:
        print(f"  错误: {e}")
else:
    print("\n所有源失败。请用 VPN 后重试，或手动下载:")
    print("  https://www.live2d.com/download/sample-data/")
    print(f"  解压后复制 Samples/Resources/Haru 到:\n  {MODEL_DIR}")
    sys.exit(1)

verify()
print("\n完成!")
