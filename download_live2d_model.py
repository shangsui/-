#!/usr/bin/env python3
"""
Live2D Haru 模型下载助手
从 Live2D 官方 GitHub 下载 Haru 免费模型文件到 lingshan_data/static/live2d/haru/

使用方法：
    python download_live2d_model.py

要求：
    - 需要网络连接（能访问 GitHub）
    - 如果 GitHub 不通, 手动下载: https://www.live2d.com/download/sample-data/
      下载 Cubism SDK for Web 后, 复制 Samples/Resources/Haru 目录下的文件到此脚本同级目录
"""
import os
import sys
import zipfile
import shutil
from io import BytesIO

try:
    import requests
except ImportError:
    print("请先安装 requests: pip install requests")
    sys.exit(1)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_DIR = os.path.join(BASE_DIR, "lingshan_data", "static", "live2d", "haru")

# Haru 模型文件的 GitHub 原始 URL
# 方案A: 从 GitHub Releases 下载 (推荐, 包含完整模型)
RELEASE_URLS = [
    "https://github.com/Live2D/CubismSdkForWeb/releases/download/5.0.0/CubismSdkForWeb-5.0.0.zip",
    "https://github.com/Live2D/CubismSdkForWeb/releases/download/4.2.4/CubismSdkForWeb-4.2.4.zip",
]

# 方案B: 直接下载单个文件 (备用, 可能被 Git LFS 影响)
SINGLE_FILE_BASE = "https://raw.githubusercontent.com/Live2D/CubismSdkForWeb/develop/Samples/Resources/Haru"
SINGLE_FILES = [
    "Haru.model3.json",
    "Haru.moc3",
    "Haru.physics3.json",
    "Haru.pose3.json",
    "Haru.2048/texture_00.png",
]


def download_file(url, save_path):
    """下载单个文件"""
    print(f"  下载: {url[:80]}...")
    resp = requests.get(url, timeout=60, stream=True)
    resp.raise_for_status()
    os.makedirs(os.path.dirname(save_path), exist_ok=True)
    with open(save_path, 'wb') as f:
        for chunk in resp.iter_content(8192):
            f.write(chunk)
    size = os.path.getsize(save_path)
    print(f"    ✓ 已保存: {save_path} ({size} bytes)")
    return size > 100  # 排除 Git LFS 指针 (约 130 bytes)


def download_from_release():
    """从 GitHub Release 下载完整 SDK 并提取 Haru"""
    for url in RELEASE_URLS:
        print(f"\n尝试从 Release 下载: {url}")
        try:
            resp = requests.get(url, timeout=120)
            if resp.status_code != 200:
                print(f"  HTTP {resp.status_code}, 尝试下一个...")
                continue

            print(f"  下载完成 ({len(resp.content)} bytes), 解压中...")
            with zipfile.ZipFile(BytesIO(resp.content)) as zf:
                # 查找 Haru 相关文件
                haru_files = [f for f in zf.namelist() if 'Haru' in f or 'haru' in f.lower()]
                if not haru_files:
                    print("  未找到 Haru 文件, 尝试下一个...")
                    continue

                print(f"  找到 {len(haru_files)} 个 Haru 相关文件")
                for f in haru_files:
                    # 提取到 MODEL_DIR, 保持相对路径结构
                    # 例如: CubismSdkForWeb-5.0.0/Samples/Resources/Haru/Haru.model3.json
                    #   → lingshan_data/static/live2d/haru/Haru.model3.json
                    parts = f.split('/')
                    # 找到 Haru 目录的索引
                    haru_idx = next((i for i, p in enumerate(parts) if p.lower() == 'haru'), None)
                    if haru_idx is not None:
                        rel_path = '/'.join(parts[haru_idx:])
                        target = os.path.join(MODEL_DIR, rel_path)
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        with zf.open(f) as src, open(target, 'wb') as dst:
                            shutil.copyfileobj(src, dst)
                        size = os.path.getsize(target)
                        if size > 100:
                            print(f"    ✓ {rel_path} ({size} bytes)")

            # 验证
            model_json = os.path.join(MODEL_DIR, "Haru.model3.json")
            if os.path.exists(model_json) and os.path.getsize(model_json) > 100:
                print(f"\n✅ Haru 模型下载成功!")
                return True

        except Exception as e:
            print(f"  失败: {e}")
            continue

    return False


def download_single_files():
    """逐个下载文件 (备用方案)"""
    print("\n尝试逐个下载...")
    success = True
    for f in SINGLE_FILES:
        url = f"{SINGLE_FILE_BASE}/{f}"
        save_path = os.path.join(MODEL_DIR, f)
        try:
            ok = download_file(url, save_path)
            if not ok:
                print(f"    ⚠ 文件可能是 Git LFS 指针, 需要手动下载")
                success = False
        except Exception as e:
            print(f"    ✗ 失败: {e}")
            success = False
    return success


def fix_model_json():
    """修正 model3.json 中的路径为相对路径"""
    model_path = os.path.join(MODEL_DIR, "Haru.model3.json")
    if not os.path.exists(model_path):
        return

    try:
        with open(model_path, 'r', encoding='utf-8') as f:
            data = json.load()

        # 修正路径: 去掉绝对路径前缀, 保留相对 Haru.model3.json 所在目录的路径
        changed = False
        if "FileReferences" in data:
            fr = data["FileReferences"]
            for key in ["Moc", "Physics", "Pose", "DisplayInfo"]:
                if key in fr and isinstance(fr[key], str):
                    val = fr[key]
                    # 去掉可能的路径前缀
                    for prefix in [
                        "Samples/Resources/Haru/",
                        "Resources/Haru/",
                        "/Samples/Resources/Haru/",
                    ]:
                        if val.startswith(prefix):
                            fr[key] = val[len(prefix):]
                            changed = True
                            break

            # 纹理路径
            if "Textures" in fr and isinstance(fr["Textures"], list):
                for i, tex in enumerate(fr["Textures"]):
                    for prefix in [
                        "Samples/Resources/Haru/",
                        "Resources/Haru/",
                    ]:
                        if tex.startswith(prefix):
                            fr["Textures"][i] = tex[len(prefix):]
                            changed = True
                            break

        # 表情文件路径
        if "Groups" in data:
            for group in data["Groups"]:
                if group.get("Target") == "Parameter":
                    continue
                # Motion/Expression groups 可能有路径引用

        if changed:
            with open(model_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            print("  ✓ 已修正 model3.json 文件路径")

    except Exception as e:
        print(f"  ⚠ 修正路径时出错: {e}")


if __name__ == "__main__":
    import json

    print("=" * 60)
    print("Live2D Haru 模型下载助手")
    print("=" * 60)
    print(f"目标目录: {MODEL_DIR}")
    print()

    # 检查是否已存在
    model_json = os.path.join(MODEL_DIR, "Haru.model3.json")
    moc3 = os.path.join(MODEL_DIR, "Haru.moc3")
    if os.path.exists(model_json) and os.path.getsize(model_json) > 100 and \
       os.path.exists(moc3) and os.path.getsize(moc3) > 100:
        print("✅ Haru 模型已存在, 无需重新下载.")
        fix_model_json()
        sys.exit(0)

    # 尝试下载
    if download_from_release():
        fix_model_json()
        sys.exit(0)

    if download_single_files():
        fix_model_json()
        print("\n✅ 模型下载完成 (逐个文件)")
        sys.exit(0)

    # 所有方案都失败
    print("\n" + "=" * 60)
    print("❌ 自动下载失败。请手动下载 Haru 模型:")
    print()
    print("  方法1: 访问 Live2D 官网下载 Cubism SDK for Web")
    print("    https://www.live2d.com/sdk/download/web/")
    print("    解压后复制 Samples/Resources/Haru 目录下所有文件到:")
    print(f"    {MODEL_DIR}")
    print()
    print("  方法2: 从 GitHub Release 下载")
    for url in RELEASE_URLS:
        print(f"    {url}")
    print()
    print("  需要的文件:")
    for f in SINGLE_FILES:
        print(f"    - {f}")
    for d in ["motions/", "expressions/"]:
        print(f"    - {d}*.json")
    print("=" * 60)
    sys.exit(1)
