"""spark (CurseForge project 361579), the performance profiler, on every server folder 建立伺服器 makes
(使用者 2026-12-08 指定). Only when the modpack does not already have it, enabled or switched off.

The background profiler is switched off in config/spark/config.json (使用者 2026-12-08：錄製交給呱馬用
RCON 做), other keys of an existing file are kept. RCON, server.properties and the start command are
not touched here. The files are the newest CurseForge release per Minecraft version and loader, each
downloaded and checked 2026-12-08 (size, SHA-256, modId spark, the backgroundProfiler key in
BackgroundSamplerManager); the download goes through patches.download_mod like every added mod.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from . import desktop_jobs as jobs
from .imblocker import has_fabric_api, jar_ids, numbers

MOD_ID = 'spark'
NAME = 'spark'
PAGE = 'https://www.curseforge.com/minecraft/mc-mods/spark'
PROJECT = 361579
WHAT = 'spark（伺服器效能分析模組）'
CONFIG = 'config/spark/config.json'
BACKGROUND = 'backgroundProfiler'

# (loader, lowest Minecraft, highest Minecraft, file id, file name, size, SHA-256). Forge and NeoForge
# files need no other mod; every Fabric file needs Fabric API (fabric-api-base, command and lifecycle
# modules) and carries its own fabric-permissions-api. 1.17 has no file named by version: not listed.
FILES = (
    ('forge', (1, 18), (1, 18, 1), 3824951, 'spark-1.9.11-forge.jar', 3175994,
     'bb16d0cb0f3c6eba871525e0d8543dda5fb183dffcb6155368f8f3853b0dd873'),
    ('forge', (1, 18, 2), (1, 18, 2), 4505375, 'spark-1.10.38-forge.jar', 2976453,
     '9de840f1c5d4a31b04d43c99ba815d5c044940417c5575dcaec0451b7aa6089c'),
    ('forge', (1, 19), (1, 19, 4), 4505309, 'spark-1.10.37-forge.jar', 2976410,
     '4c23770f0dc561390f4ace9818257dbee5d195fe72373c3a03cd8bddb4c011f2'),
    ('forge', (1, 20), (1, 20, 1), 4738952, 'spark-1.10.53-forge.jar', 3114590,
     'eba275ba9bb0cb5b542913c3138c6eeff6a752898266d63d125d185f26ac99ed'),
    ('forge', (1, 20, 2), (1, 20, 2), 4763990, 'spark-1.10.54-forge.jar', 3114633,
     'b2c289c40dc2dd26729b8678e320c9db1cae1d25681240bb0e3a7e82b076920d'),
    ('forge', (1, 20, 3), (1, 20, 4), 4950608, 'spark-1.10.58-forge.jar', 3127308,
     'f748ed6f33760b69521f5daa9df3ac9257bc07564b69c900640711ddeaefd76a'),
    ('forge', (1, 20, 5), (1, 20, 6), 5321149, 'spark-1.10.66-forge.jar', 3128965,
     '00dc205f9cd4ea5d313a8ebda30fd9371800c72d0bc840cce746f24f074faf4a'),
    ('forge', (1, 21), (1, 21, 1), 5759669, 'spark-1.10.109-forge.jar', 3650710,
     '4b799336d988e8d64c8f21e7131bc029ce35721118522a5aa0bf026afe5d1b52'),
    ('forge', (1, 21, 3), (1, 21, 3), 5924845, 'spark-1.10.119-forge.jar', 3639677,
     '4ff79358e54309b4160ef292d351baf4e6f6aad0c513e25442f04826a2162aff'),
    ('forge', (1, 21, 4), (1, 21, 4), 5971510, 'spark-1.10.121-forge.jar', 3639676,
     '85aea111e70cba2490775b0d98cc875ad4f9e02efb23946ce2970ab562c9316e'),
    ('forge', (1, 21, 5), (1, 21, 5), 6569245, 'spark-1.10.138-forge.jar', 3805733,
     '8e8df15b5f54b0455747287edc7872ef31307b35ea9ffa2443652ca0bd052108'),
    ('forge', (1, 21, 6), (1, 21, 8), 6796737, 'spark-1.10.142-forge.jar', 3833728,
     'b11e75e250eb160131540b84c9b2a00291899397627db4e0064aaaf795f1fae0'),
    ('forge', (1, 21, 9), (1, 21, 10), 7094479, 'spark-1.10.152-forge.jar', 3869041,
     'b3305efdbec3e403fcd9a4901402a00ca2e339768fa59f89e72a79633f6db360'),
    ('forge', (1, 21, 11), (1, 21, 11), 7815763, 'spark-1.10.170-forge.jar', 3958291,
     '65f9862e8156a5b82e579e49db24924bc927fa9628f2af397f2bfbc622679b1c'),
    ('forge', (26, 1), (26, 3), 8918568, 'spark-1.10.187-forge.jar', 3910300,
     'e6c18dc358263941b6f9da9d2060b1999624b5d9014088e61854a31908e85f5d'),
    ('neoforge', (1, 20, 3), (1, 20, 4), 5243943, 'spark-1.10.61-neoforge.jar', 3102789,
     '3f3307edacb30b90577edb7627bb14fa9de62eb07018fcba0358299edabe1b45'),
    ('neoforge', (1, 20, 5), (1, 20, 6), 5302031, 'spark-1.10.65-neoforge.jar', 3105137,
     '3fdc80d87b6f5c480f6d8b42ceb746e8f2b5b524f338de69be25cd4292eb4cd2'),
    ('neoforge', (1, 21), (1, 21), 5759671, 'spark-1.10.109-neoforge.jar', 3653601,
     'a23787e228aa077f64cdc9e00db82b47a8c689a256c8ce062eb6ccdae0562df1'),
    ('neoforge', (1, 21, 1), (1, 21, 1), 6225208, 'spark-1.10.124-neoforge.jar', 3642581,
     '647e8a81afbe414dba1df4ba15fd06c5d32d4cb544e68828405e8e074c2e16db'),
    ('neoforge', (1, 21, 2), (1, 21, 2), 5835269, 'spark-1.10.113-neoforge.jar', 3653676,
     '94b2fdd5c09d8dbca282401ba37bfb604541c25f1747deda63587d9a1b2689d2'),
    ('neoforge', (1, 21, 3), (1, 21, 3), 5924848, 'spark-1.10.119-neoforge.jar', 3642469,
     '30c47967f28d2584cc36cc6f67f29a95b21547fc01b8ef559583c4e1b1541f7a'),
    ('neoforge', (1, 21, 4), (1, 21, 4), 5971514, 'spark-1.10.121-neoforge.jar', 3642468,
     '36484e6cda55d485a5ad27f5ea6b080af7f00bbffbd8ebd0a3ea4b588d14f632'),
    ('neoforge', (1, 21, 5), (1, 21, 5), 6569247, 'spark-1.10.138-neoforge.jar', 3808524,
     'c1221d4674961d55fe0e40f7ee55f7d9cecb930e2e592405b6f6d88ea2b553ee'),
    ('neoforge', (1, 21, 6), (1, 21, 8), 6796745, 'spark-1.10.142-neoforge.jar', 3834500,
     '9029cd1c1dd431a1e7c62708946428f9e3cc33c6eece06ebcac24fffa76c9e09'),
    ('neoforge', (1, 21, 9), (1, 21, 10), 7094485, 'spark-1.10.152-neoforge.jar', 3869175,
     'e6d42cc4c3ae923c02be8ee6cae0d8bcd3fd7144243123792dd9103a9c555e66'),
    ('neoforge', (1, 21, 11), (1, 21, 11), 7815766, 'spark-1.10.170-neoforge.jar', 3958504,
     'adbcd6abee331a94b1928d14f44f0c07f7ccbaa13db457a4a35c98d85712ea4f'),
    ('neoforge', (26, 1), (26, 3), 8918574, 'spark-1.10.187-neoforge.jar', 3910570,
     '88e7cc1a9ecd4c9ad22434fe2f168155baeb0ce2afba0a30269e542602e9d442'),
    ('fabric', (1, 18), (1, 18, 1), 3824949, 'spark-1.9.11-fabric.jar', 3263415,
     '9aaca4aa6e415dae2970ddc0784d2414d39a7517c137ce925fba15dda0e30801'),
    ('fabric', (1, 18, 2), (1, 18, 2), 4533222, 'spark-1.10.39-fabric.jar', 2941904,
     '7ee303e627400d27bc7c96a8e3536a93ea7c47f35cafeaa8fc7447a91813dfff'),
    ('fabric', (1, 19), (1, 19, 4), 4505310, 'spark-1.10.37-fabric.jar', 2941997,
     'f778e98787946a8694ce603b963d8ba9077370f474384da38c607bcf4bb774ef'),
    ('fabric', (1, 20), (1, 20, 1), 4738953, 'spark-1.10.53-fabric.jar', 3082974,
     '00c034e684fa4471b41539dc29a8d39cc6f22eb29b2fa423895efc978a391d2d'),
    ('fabric', (1, 20, 2), (1, 20, 2), 4763991, 'spark-1.10.54-fabric.jar', 3079292,
     'ba06d2c52a57ad0ec4014c06414fb105ed0ff0b0b72b8f35d3a858d457aca79c'),
    ('fabric', (1, 20, 3), (1, 20, 4), 4950610, 'spark-1.10.58-fabric.jar', 3066467,
     '25627e40aabb87e888e6953cfa94f8aff7922b3c2e3687567c9ec1c2b4982f67'),
    ('fabric', (1, 20, 5), (1, 20, 6), 5302030, 'spark-1.10.65-fabric.jar', 3069361,
     'd273f7a19c1c7cd78505e3816d24378d2c6325dfecb26f4d7544c63f87554287'),
    ('fabric', (1, 21), (1, 21, 1), 5759670, 'spark-1.10.109-fabric.jar', 3609981,
     'fafc121ac53dab1c32e74b7a1cae47d54435ba4cbeeda1180dc96675a7757047'),
    ('fabric', (1, 21, 2), (1, 21, 2), 5835268, 'spark-1.10.113-fabric.jar', 3610649,
     '0fa9c950684105657917d1189ee90e785a48062cb35b6427118a3f84b90a593f'),
    ('fabric', (1, 21, 3), (1, 21, 3), 5924846, 'spark-1.10.119-fabric.jar', 3600052,
     'c8e7fb7f58cc92ff8cd2e30883b27589dc378483773bd6448363bd5c6eeb7279'),
    ('fabric', (1, 21, 4), (1, 21, 4), 5971513, 'spark-1.10.121-fabric.jar', 3600052,
     '135043024f1bd5806e85da8b2bdf15878c5598bf7daace5d130236ff009bb76f'),
    ('fabric', (1, 21, 5), (1, 21, 5), 6569246, 'spark-1.10.138-fabric.jar', 3767078,
     '1e25b3ca4b7278ff3fdc4f7baa5692d30c2ac8be80b7eae9e1c4edb09f74b753'),
    ('fabric', (1, 21, 6), (1, 21, 8), 6796742, 'spark-1.10.142-fabric.jar', 3793974,
     '530d544e9c55d97e594e313bcdac5b44239d5b15d0e78af576e2c4d31bd2cd2d'),
    ('fabric', (1, 21, 9), (1, 21, 10), 7094483, 'spark-1.10.152-fabric.jar', 3829180,
     '525da847f376ceb695bcf1b15acf186c7590bb57e206df9af42108527a4ffd9e'),
    ('fabric', (1, 21, 11), (1, 21, 11), 7815764, 'spark-1.10.170-fabric.jar', 3921256,
     '53652a6682d69b1a8924ee9ae8e61925551639ab540bd53f9814b1129435e7e5'),
    ('fabric', (26, 1), (26, 3), 8918571, 'spark-1.10.187-fabric.jar', 3838499,
     '3fc00663caa542b1e78333730609b4eb2568326628e3666a3938ad58cbc9acc6'),
)


def mod_file(entry) -> dict:
    _, _, _, file_id, name, size, sha = entry
    digits = str(file_id)
    url = f'https://mediafilez.forgecdn.net/files/{digits[:4]}/{int(digits[4:])}/{name}'
    return dict(projectID=PROJECT, fileID=file_id, fileName=name, size=size, sha256=sha, url=url, name=NAME, page=PAGE)


def present(mods: Path) -> dict | None:
    """{'file', 'enabled'} when the mods folder has spark under any file name (also name.jar.disabled)."""
    try:
        files = sorted(p for p in Path(mods).iterdir() if p.is_file())
    except OSError:
        return None
    for p in files:
        name = p.name.lower()
        enabled = name.endswith('.jar')
        if (enabled or (name.endswith('.disabled') and '.jar' in name)) and MOD_ID in jar_ids(p):
            return dict(file=p.name, enabled=enabled)
    return None


def choose(kind: str, mc: str, folder: Path) -> tuple[dict | None, str]:
    """(file to install, '') or (None, why none fits) for a server of this loader and Minecraft version."""
    version = numbers(mc)
    if not kind or not version:
        return None, '讀不到 Minecraft 版本或模組載入器'
    if kind == 'neoforge' and version < (1, 20, 2):
        kind = 'forge'  # NeoForge for 1.20.1 still loads Forge mods
    for entry in FILES:
        loader, low, high = entry[:3]
        if loader == kind and low <= version <= high:
            if kind == 'fabric' and not has_fabric_api(folder):
                return None, 'Fabric 版的 spark 需要 Fabric API，但這個整合包沒有，為了不讓伺服器開不起來沒有安裝'
            return mod_file(entry), ''
    return None, f'spark 沒有支援 Minecraft {mc}（{kind}）的版本'


def background_off(server: Path) -> str:
    """Set backgroundProfiler to false in the server's spark config, keeping every other key. '' when
    done, else why the file was left as it is."""
    path = Path(server)/CONFIG
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError) as exc:
            return f'{CONFIG} 讀不懂，沒有更動（{type(exc).__name__}）'
        if not isinstance(data, dict):
            return f'{CONFIG} 不是 spark 的設定格式，沒有更動'
        if data.get(BACKGROUND) is False:
            return ''
    data[BACKGROUND] = False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False)+'\n', encoding='utf-8')
    return ''


def ensure(server: Path, loader: dict, home: Path, notify=lambda *_: None, cancelled=lambda: False,
           session=None, download=None) -> dict:
    """Put spark into the new server folder when it lacks it and switch its background profiler off.
    Never raises except for stop: the server is built either way, and 'line' says what happened."""
    from . import patches
    download = download or patches.download_mod
    server = Path(server); mods = server/'mods'
    try:
        found = present(mods)
        if found and not found['enabled']:
            return dict(state='disabled', file=found['file'],
                        line=f'{WHAT}在這個整合包裡被停用（{found["file"]}），沒有重新安裝。')
        state = 'present'; file = found['file'] if found else ''
        if not found:
            mod, why = choose(loader.get('kind', ''), loader.get('mc', ''), server)
            if not mod:
                return dict(state='unsupported', line=f'沒有安裝 {WHAT}：{why}。')
            notify(35, '加裝 spark', '從 CurseForge 下載伺服器效能分析模組')
            source = download(mod, home, lambda v: notify(35, '加裝 spark', f'下載 {v}%'), session, cancelled)
            target = mods/mod['fileName']
            if target.exists():
                return dict(state='failed', line=f'沒有安裝 {WHAT}：mods 裡已有同名的檔案 {mod["fileName"]}。')
            shutil.copyfile(source, target)
            state = 'installed'; file = mod['fileName']
        problem = background_off(server)
        done = f'已從 CurseForge 安裝 {WHAT}（{file}）' if state == 'installed' else f'已有 {WHAT}（{file}），沒有重複安裝'
        tail = f'；背景錄製沒有關閉：{problem}' if problem else '，背景錄製已關閉（config/spark/config.json 的 backgroundProfiler=false）'
        return dict(state=state, file=file, config_problem=problem, line=done+tail+'。')
    except InterruptedError:
        raise
    except Exception as exc:
        return dict(state='failed', line=f'沒有安裝 {WHAT}：{jobs.explain_error(exc)} 伺服器照常建立。')
