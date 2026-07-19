# -*- coding: utf-8 -*-
from flask import Flask, request, jsonify, render_template_string, redirect, url_for, session, Response, stream_with_context
from flask_cors import CORS
import datetime
from collections import Counter
import base64
import time as time_mod
import functools
import requests
import uuid
import re
import logging
import json
import os
from urllib.parse import urlencode, unquote, urlsplit, urlunsplit, parse_qsl
# 注: pandas/numpy 仅在首次生成 tourist_stats.json 时需要，日常运行不需要
# 如需重新生成统计数据，运行: python -c "from A import _regenerate_stats; _regenerate_stats()"

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "lingshan_shengjing_2026")
app.permanent_session_lifetime = datetime.timedelta(days=7)
CORS(app)

# 配置日志
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ====================== 数据持久化配置 ======================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "lingshan_data")
os.makedirs(DATA_DIR, exist_ok=True)

# 数据文件路径
ACCOUNT_FILE = os.path.join(DATA_DIR, "accounts.json")
CHAT_RECORDS_FILE = os.path.join(DATA_DIR, "chat_records.json")
DYNAMIC_FILE = os.path.join(DATA_DIR, "dynamic.json")
RATING_FILE = os.path.join(DATA_DIR, "rating.json")
CONVERSATIONS_FILE = os.path.join(DATA_DIR, "conversations.json")
KNOWLEDGE_FILE = os.path.join(DATA_DIR, "knowledge.json")
REPORT_FILE = os.path.join(DATA_DIR, "reports.json")
TOURIST_STATS_FILE = os.path.join(DATA_DIR, "tourist_stats.json")
ANNOUNCEMENTS_FILE = os.path.join(DATA_DIR, "announcements.json")
USER_STATUS_FILE = os.path.join(DATA_DIR, "user_status.json")
TICKET_ORDERS_FILE = os.path.join(DATA_DIR, "ticket_orders.json")


# ====================== 数据加载/保存函数 ======================
def load_data(filename, default_value):
    if os.path.exists(filename):
        try:
            with open(filename, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"加载{filename}失败: {e}")
    return default_value


def save_data(filename, data):
    try:
        with open(filename, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"保存{filename}失败: {e}")


# ====================== 简单内存缓存 ======================
_cache = {}
_reply_cache = {}

REPLY_CACHE_TTL_SECONDS = 600

def cached(ttl_seconds=30):
    """装饰器：在内存中缓存函数结果，默认30秒过期"""
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            key = func.__name__
            now = time_mod.time()
            if key in _cache:
                val, expiry = _cache[key]
                if now < expiry:
                    return val
            result = func(*args, **kwargs)
            _cache[key] = (result, now + ttl_seconds)
            return result
        return wrapper
    return decorator


def normalize_cache_key(query):
    return re.sub(r"\s+", "", (query or "").strip().lower())[:200]


def get_cached_reply(query):
    key = normalize_cache_key(query)
    if not key:
        return None
    cached_value = _reply_cache.get(key)
    if not cached_value:
        return None
    value, expiry = cached_value
    if time_mod.time() >= expiry:
        _reply_cache.pop(key, None)
        return None
    return value


def set_cached_reply(query, value):
    key = normalize_cache_key(query)
    if key and value:
        _reply_cache[key] = (value, time_mod.time() + REPLY_CACHE_TTL_SECONDS)


TEXT_VALUE_KEYS = {"answer", "text", "content", "result", "value", "message", "summary", "output"}
TEXT_CONTAINER_KEYS = {"outputs", "detail", "data", "content", "result", "message", "output"}
TEXT_SKIP_KEYS = {
    "request_id", "conversation_id", "message_id", "date", "id", "role", "type",
    "event_type", "content_type", "is_completion", "status", "code", "usage",
    "created_at", "updated_at", "finish_reason"
}
NON_TEXT_CONTENT_TYPES = {
    "status", "tool_call", "function_call", "image", "audio", "file", "citation",
    "reference", "usage", "debug", "trace"
}
NON_TEXT_EVENT_TYPES = {
    "status", "tool_call", "function_call", "workflow", "node", "debug", "trace"
}


def clean_stream_text(value):
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or text == "[DONE]":
        return ""
    return text


def append_stream_text(current, incoming):
    incoming = clean_stream_text(incoming)
    if not incoming:
        return current, ""
    if incoming in current:
        return current, ""
    if current and incoming.startswith(current):
        return incoming, incoming[len(current):]
    if current and current.endswith(incoming):
        return current, ""
    return current + incoming, incoming


def is_text_stream_event(event):
    if not isinstance(event, dict):
        return False
    content_type = str(event.get("content_type", "")).lower()
    event_type = str(event.get("event_type", "")).lower()
    return content_type not in NON_TEXT_CONTENT_TYPES and event_type not in NON_TEXT_EVENT_TYPES


def extract_stream_text(value):
    parts = []

    def walk(node, key_hint=""):
        if isinstance(node, str):
            if key_hint in TEXT_VALUE_KEYS:
                text = clean_stream_text(node)
                if text:
                    parts.append(text)
            return
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return

        for key, child in node.items():
            if key in TEXT_SKIP_KEYS:
                continue
            if isinstance(child, str):
                if key in TEXT_VALUE_KEYS:
                    text = clean_stream_text(child)
                    if text:
                        parts.append(text)
                continue
            if key in TEXT_CONTAINER_KEYS or isinstance(child, (dict, list)):
                walk(child, key)

    walk(value)

    combined = ""
    for part in parts:
        combined, _ = append_stream_text(combined, part)
    return combined

# ====================== 加载所有数据 ======================
account_list = load_data(ACCOUNT_FILE, {
    "admin": {"pwd": "123456", "avatar": "1", "name": "景区管理员", "phone": ""}
})
chat_records = load_data(CHAT_RECORDS_FILE, [])
dynamic_list = load_data(DYNAMIC_FILE, [])
rating_records = load_data(RATING_FILE, [])
user_conversations = load_data(CONVERSATIONS_FILE, {})
announcements_list = load_data(ANNOUNCEMENTS_FILE, [])
user_status = load_data(USER_STATUS_FILE, {})
tourist_stats = load_data(TOURIST_STATS_FILE, {})
ticket_orders = load_data(TICKET_ORDERS_FILE, [])

avatar_list = ["1", "2", "3", "4", "5", "6"]

TICKET_PRODUCTS = {
    "adult": {"name": "成人票", "price": 210, "desc": "适用于普通成人游客"},
    "half": {"name": "优待票", "price": 105, "desc": "学生、老人等凭有效证件入园"},
    "child": {"name": "儿童预约票", "price": 0, "desc": "1.4米以下儿童免票，需随成人预约"},
}

# ====================== 百度千帆AI配置 ======================
APP_ID = os.getenv("QIANFAN_APP_ID", "")
TOKEN = os.getenv("QIANFAN_TOKEN", "")

HEADERS = {
    "Content-Type": "application/json",
    "Authorization": f"Bearer {TOKEN}"
}

# 智能体是否开启 SSE 流式输出（数字人智能体必须使用流式调用）
AGENT_STREAMING_ENABLED = True

# ====================== Live2D + 百度TTS配置 ======================
# Live2D模型路径（相对于static目录）
LIVE2D_MODEL_PATH = "live2d/haru/Haru.model3.json"
LIVE2D_MODEL_NAME = "Haru"  # 模型名称
LIVE2D_ENABLED = True       # 是否启用Live2D渲染（关闭则使用动画角色+语音）

# 百度TTS短文本在线合成 (复用千帆TOKEN鉴权)
# 文档: https://ai.baidu.com/ai-doc/SPEECH/Qk38y8lrl
TTS_ENDPOINT = "https://tsn.baidu.com/text2audio"
# aue=6 → WAV (Web Audio API可直接解码, 方便口型分析)
# per=0  → 度小美(基础女声), per=1→度小宇(基础男声), per=5003→度逍遥(精品男声)
TTS_PARAMS = "lan=zh&ctp=1&aue=6&spd=5&pit=5&vol=10&per=0"
TTS_CACHE_DIR = os.path.join(DATA_DIR, "tts_cache")
os.makedirs(TTS_CACHE_DIR, exist_ok=True)

# 静态文件目录 (Live2D模型等)
STATIC_DIR = os.path.join(DATA_DIR, "static")
os.makedirs(STATIC_DIR, exist_ok=True)

TENCENT_DH_CONFIG_FILE = os.path.join(DATA_DIR, "tencent_digital_human_config.json")
DEFAULT_TENCENT_DH_CONFIG = {
    "enabled": True,
    "activeProfile": "xiaoling",
    "embedMode": "sdk",
    "h5AppUrl": "",
    "sdk_base_url": "https://virtual-human-1251316161.cos.ap-beijing.myqcloud.com/ivh_sdk/api_h5/demo/",
    "virtualmanProjectId": "a1daa02a6e52471d86debc982141850d",
    "sign": "GPLHfuwo5VrDTAnfQHpJoE+9p7JWKGLFRPoNmbmTgWFHO31KTy2Udg6vmt+aQWdxMzNpaoSQiXDtsTR80vQjAsJLiTH3+IVjGvSd0ohNeSsntRPKFfoKXF/OhbewrUPXsc2+oAyNd2QhHh5oSw5JwA==",
    "autoMarquee": "0",
    "isShowSubtitle": "1",
    "subtitleOrigins": "1,2,4",
    "isOpenAI": "false",
    "virtualmanTypeV2": "real_man_2d",
    "alphaChannelEnable": "0",
    "assetVirtualmanKey": "",
    "displayScale": "1.18",
    "displayOffsetY": "0",
    "volume": "1",
    "greeting": "欢迎来到灵山胜境，我是您的 AI 导游小灵。"
}
tencent_dh_config = load_data(TENCENT_DH_CONFIG_FILE, DEFAULT_TENCENT_DH_CONFIG)


def get_tencent_dh_config():
    config = dict(DEFAULT_TENCENT_DH_CONFIG)
    if isinstance(tencent_dh_config, dict):
        config.update(tencent_dh_config)
    base_url = str(config.get("sdk_base_url") or DEFAULT_TENCENT_DH_CONFIG["sdk_base_url"]).strip()
    if not base_url.endswith("/"):
        base_url += "/"
    config["sdk_base_url"] = base_url
    config["sign"] = unquote(str(config.get("sign", ""))).strip()
    return config


def build_tencent_dh_query(config=None):
    config = config or get_tencent_dh_config()
    params = {
        "autoMarquee": str(config.get("autoMarquee", "0")),
        "virtualmanProjectId": str(config.get("virtualmanProjectId", "")).strip(),
        "sign": unquote(str(config.get("sign", ""))).strip(),
        "isShowSubtitle": str(config.get("isShowSubtitle", "1")),
        "subtitleOrigins": str(config.get("subtitleOrigins", "1,2,4")),
        "isOpenAI": str(config.get("isOpenAI", "false")).lower(),
        "virtualmanTypeV2": str(config.get("virtualmanTypeV2", "real_man_2d")),
        "alphaChannelEnable": str(config.get("alphaChannelEnable", "0")),
    }
    asset_key = str(config.get("assetVirtualmanKey", "")).strip()
    if asset_key:
        params["assetVirtualmanKey"] = asset_key
    return urlencode(params)


def sanitize_tencent_h5_url(h5_url):
    h5_url = str(h5_url or "").strip()
    if not h5_url:
        return ""
    try:
        parts = urlsplit(h5_url)
        query_pairs = parse_qsl(parts.query, keep_blank_values=True)
        params = {key: value for key, value in query_pairs}
        params["isOpenAI"] = "false"
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))
    except Exception:
        return h5_url.replace("isOpenAI=true", "isOpenAI=false").replace("isOpenAI=True", "isOpenAI=false")


def parse_tencent_h5_url(h5_url):
    h5_url = sanitize_tencent_h5_url(h5_url)
    if not h5_url:
        return "", {}
    try:
        parts = urlsplit(h5_url)
        path = parts.path or "/"
        base_path = path.rsplit("/", 1)[0] + "/"
        base_url = urlunsplit((parts.scheme, parts.netloc, base_path, "", ""))
        params = {key: value for key, value in parse_qsl(parts.query, keep_blank_values=True)}
        params["isOpenAI"] = "false"
        return base_url, params
    except Exception:
        return "", {}


def build_tencent_dh_bridge_url(config=None):
    config = config or get_tencent_dh_config()
    h5_app_url = str(config.get("h5AppUrl", "")).strip()
    if str(config.get("embedMode", "sdk")) == "h5" and h5_app_url:
        _, h5_params = parse_tencent_h5_url(h5_app_url)
        query = urlencode(h5_params) if h5_params else build_tencent_dh_query(config)
        return "/tencent-digital-human-bridge" + (("?" + query) if query else "")
    query = build_tencent_dh_query(config)
    return "/tencent-digital-human-bridge" + (("?" + query) if query else "")


def is_tencent_dh_enabled():
    return bool(get_tencent_dh_config().get("enabled", True))


# ====================== 全局设计系统 ======================
# 灵山胜境 · 中国红+金色主题 · 参照故宫/八达岭/皇城相府官网风格

GOOGLE_FONTS_HEAD = '''
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Noto+Serif+SC:wght@300;400;500;600;700&display=swap" rel="stylesheet">
'''

def get_design_system_css():
    """返回所有页面共享的基础 CSS 变量和全局样式 — 中国红+金色主题"""
    return '''
:root {
  --red-primary: #C41A1A;  --red-deep: #8B0000;  --red-light: #E85050;  --red-bg: #FFF5F5;
  --gold-primary: #C9A96E;  --gold-light: #E8D5A3;  --gold-dark: #8B6914;
  --warm-white: #FFFFFF;  --warm-light: #F5F0E8;  --warm-card: #FFFFFF;  --warm-border: #E8E0D5;
  --nav-layer: #FBF7EF;  --nav-border: rgba(139,0,0,0.08);
  --text-primary: #2C2C2C;  --text-secondary: #6B6B6B;  --text-muted: #A0A0A0;
  --success: #2E7D32;  --warning: #F57C00;  --error: #C62828;  --info: #1565C0;
  --font-display: "Noto Serif SC","STSong","Songti SC","SimSun",serif;
  --font-body: "Noto Serif SC","Source Han Serif SC","STSong","Microsoft YaHei",sans-serif;
  --shadow-sm: 0 1px 3px rgba(139,0,0,0.06);
  --shadow-md: 0 4px 12px rgba(139,0,0,0.08);
  --shadow-lg: 0 8px 30px rgba(139,0,0,0.10);
  --shadow-xl: 0 12px 40px rgba(139,0,0,0.12);
  --radius-sm: 6px;  --radius-md: 10px;  --radius-lg: 16px;  --radius-xl: 20px;  --radius-full: 9999px;
  --transition-fast: 0.2s ease;  --transition-base: 0.3s ease;  --transition-slow: 0.5s ease;
}
*{margin:0;padding:0;box-sizing:border-box;}
html{scroll-behavior:smooth;}
body{font-family:var(--font-body);color:var(--text-primary);background:var(--warm-white);overflow-x:hidden;}

/* ===== 通用区块 ===== */
.section{padding:80px 20px;max-width:1100px;margin:0 auto;}
.section-alt{background:var(--warm-light);}
.section-label{text-align:center;font-size:12px;letter-spacing:5px;color:var(--red-primary);margin-bottom:8px;}
.section-title{text-align:center;font-size:clamp(22px,3.5vw,34px);font-weight:500;color:var(--text-primary);letter-spacing:6px;margin-bottom:12px;}
.section-line{width:50px;height:2px;background:var(--gold-primary);margin:0 auto 40px;position:relative;}
.section-line::after{content:"";position:absolute;top:-3px;left:50%;transform:translateX(-50%);width:8px;height:8px;background:var(--red-primary);border-radius:50%;}
.page-header{background:linear-gradient(135deg,var(--red-deep),var(--red-primary));color:#fff;padding:32px 24px;text-align:center;border-radius:0 0 var(--radius-xl) var(--radius-xl);margin-bottom:24px;}
.page-header h1{font-family:var(--font-display);font-size:clamp(22px,4vw,32px);font-weight:500;letter-spacing:4px;}
.page-header p{font-size:14px;opacity:0.8;margin-top:6px;letter-spacing:1px;}

/* ===== 卡片 ===== */
.card{background:var(--warm-card);border-radius:var(--radius-lg);padding:24px;box-shadow:var(--shadow-md);border:1px solid var(--warm-border);transition:transform var(--transition-base),box-shadow var(--transition-base);}
.card:hover{transform:translateY(-2px);box-shadow:var(--shadow-lg);}

/* ===== 按钮 ===== */
.btn{display:inline-block;padding:12px 36px;border-radius:var(--radius-sm);font-size:14px;letter-spacing:3px;text-decoration:none;cursor:pointer;border:none;font-family:inherit;transition:all var(--transition-base);}
.btn-primary{background:var(--red-primary);color:#fff;}
.btn-primary:hover{background:var(--red-deep);transform:translateY(-1px);box-shadow:0 4px 12px rgba(196,26,26,0.3);}
.btn-outline{background:transparent;color:var(--red-primary);border:1.5px solid var(--red-primary);}
.btn-outline:hover{background:var(--red-primary);color:#fff;}
.btn-gold{background:var(--gold-primary);color:#fff;}
.btn-gold:hover{background:var(--gold-dark);transform:translateY(-1px);}
.btn-white-outline{background:transparent;color:#fff;border:1.5px solid rgba(255,255,255,0.6);}
.btn-white-outline:hover{background:rgba(255,255,255,0.15);border-color:#fff;}

/* ===== 淡入动画 ===== */
.fade-in{opacity:0;transform:translateY(24px);transition:opacity 0.7s ease,transform 0.7s ease;}
.fade-in.visible{opacity:1;transform:translateY(0);}

/* ===== 响应式 ===== */
@media(max-width:768px){
  .section{padding:48px 16px;}
  .btn{padding:10px 28px;font-size:13px;letter-spacing:2px;}
}
@media(max-width:480px){
  .section-title{font-size:20px;letter-spacing:3px;}
  .section-label{font-size:10px;letter-spacing:3px;}
}
'''


def get_footer():
    """统一页脚 — 深红底+金色品牌，跨所有页面共享"""
    return '''
<footer style="background:var(--red-deep,#8B0000);color:rgba(255,255,255,0.85);padding:48px 20px 32px;margin-top:60px;font-family:'Noto Serif SC',serif;">
  <div style="max-width:1100px;margin:0 auto;display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:32px;">
    <div>
      <div style="font-size:18px;letter-spacing:6px;color:var(--gold-primary,#C9A96E);margin-bottom:16px;">灵 山 胜 境</div>
      <p style="font-size:13px;line-height:2;color:rgba(255,255,255,0.6);">
        国家AAAAA级旅游景区<br>
        世界佛教论坛永久会址<br>
        江苏省无锡市太湖西北部马山镇
      </p>
    </div>
    <div>
      <div style="font-size:15px;color:var(--gold-light,#E8D5A3);margin-bottom:12px;letter-spacing:2px;">联系我们</div>
      <p style="font-size:13px;line-height:2;color:rgba(255,255,255,0.6);">
        &#x260E; 客服电话：0510-8568-0666<br>
        &#x1F4E7; 电子邮箱：service@lingshan.com<br>
        &#x1F4CD; 地址：无锡市滨湖区马山镇
      </p>
    </div>
    <div>
      <div style="font-size:15px;color:var(--gold-light,#E8D5A3);margin-bottom:12px;letter-spacing:2px;">游客服务</div>
      <p style="font-size:13px;line-height:2.2;">
        <a href="/guide" style="color:rgba(255,255,255,0.6);text-decoration:none;">AI 智慧导览</a><br>
        <a href="/services" style="color:rgba(255,255,255,0.6);text-decoration:none;">门票 & 路线</a><br>
        <a href="/predict" style="color:rgba(255,255,255,0.6);text-decoration:none;">客流预测</a><br>
        <a href="/dynamic" style="color:rgba(255,255,255,0.6);text-decoration:none;">游客社区</a>
      </p>
    </div>
    <div style="text-align:center;">
      <div style="width:80px;height:80px;background:rgba(255,255,255,0.1);border:1px solid rgba(255,255,255,0.2);margin:0 auto 12px;display:flex;align-items:center;justify-content:center;border-radius:8px;">
        <span style="font-size:11px;color:rgba(255,255,255,0.4);">公众号</span>
      </div>
      <p style="font-size:11px;color:rgba(255,255,255,0.4);">关注微信公众号</p>
    </div>
  </div>
  <div style="text-align:center;margin-top:40px;padding-top:20px;border-top:1px solid rgba(255,255,255,0.1);font-size:12px;color:rgba(255,255,255,0.35);">
    &copy; 2026 灵山胜境 · 东方佛国 &nbsp;|&nbsp; 苏ICP备XXXXXXXX号 &nbsp;|&nbsp; 版权所有
  </div>
</footer>
'''


# ====================== 静态文件服务 ======================
@app.route('/assets/<path:filename>')
def serve_static(filename):
    from flask import send_from_directory
    return send_from_directory(STATIC_DIR, filename)


@app.route('/tencent-digital-human-bridge')
def tencent_digital_human_bridge():
    """Same-origin bridge for Tencent Cloud digital human H5 demo."""
    dh_config = get_tencent_dh_config()
    h5_base_url, _ = parse_tencent_h5_url(dh_config.get("h5AppUrl", ""))
    base_url = h5_base_url or dh_config["sdk_base_url"]
    try:
        resp = requests.get(base_url + "index.html", timeout=10, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        html_text = resp.content.decode("utf-8", errors="replace")
    except Exception as e:
        logger.error(f"腾讯云数字人桥接页加载失败: {e}")
        return """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<style>html,body{margin:0;height:100%;display:flex;align-items:center;justify-content:center;background:#eef5ff;color:#334155;font-family:Arial,"Microsoft YaHei",sans-serif;}</style>
</head><body>腾讯云数字人加载失败，请检查网络或签名配置。</body></html>""", 502

    bridge_script = """
<script>
(function () {
  var DEFAULT_VOLUME = __TENCENT_DH_VOLUME__;
  function notify(status, detail) {
    try { window.parent.postMessage({ type: 'tencent-dh-status', status: status, detail: detail || '' }, '*'); } catch (e) {}
  }
  function applyVolume(volume) {
    var nextVolume = Number(volume);
    if (!Number.isFinite(nextVolume)) nextVolume = DEFAULT_VOLUME;
    if (!Number.isFinite(nextVolume)) return;
    nextVolume = Math.max(0, Math.min(1, nextVolume));
    try {
      if (window.IVH && typeof window.IVH.setVolume === 'function') {
        window.IVH.setVolume(nextVolume);
        notify('volume-set', String(nextVolume));
      }
    } catch (e) { notify('volume-error', e && e.message ? e.message : String(e)); }
  }
  function playText(text, retry, options) {
    text = (text || '').trim();
    if (!text) return;
    retry = typeof retry === 'number' ? retry : 60;
    options = options || {};
    try {
      applyVolume(options.volume);
      if (typeof window.sendText === 'function') {
        window.sendText(text, true, retry);
        notify('play-requested');
        return;
      }
      if (window.IVH && typeof window.IVH.play === 'function') {
        window.IVH.play({ command: 'text', data: text, chatCommand: 'NotUseChat' });
        notify('play-requested');
        return;
      }
    } catch (e) {
      notify('play-error', e && e.message ? e.message : String(e));
      return;
    }
    if (retry > 0) setTimeout(function () { playText(text, retry - 1, options); }, 300);
    else notify('not-ready', '请先点击数字人区域的开始服务按钮。');
  }
  function stopPlay() {
    try {
      if (window.IVH && typeof window.IVH.stop === 'function') window.IVH.stop();
      notify('stopped');
    } catch (e) { notify('stop-error', e && e.message ? e.message : String(e)); }
  }
  window.addEventListener('message', function (event) {
    var msg = event.data || {};
    if (msg.type === 'tencent-dh-speak') playText(msg.text || '', 80, msg);
    if (msg.type === 'tencent-dh-stop') stopPlay();
  });
  notify('bridge-ready');
})();
</script>
"""
    bridge_script = bridge_script.replace("__TENCENT_DH_VOLUME__", str(dh_config.get("volume", "1") or "1"))
    if "<head>" in html_text:
        html_text = html_text.replace("<head>", f'<head><base href="{base_url}">', 1)
    local_origin = request.host_url.rstrip("/")
    html_text = html_text.replace("./css/index.css?_t=20251209v1", f"{local_origin}/tencent-dh-css/index.css?_t=20251209v1")
    if "</body>" in html_text:
        html_text = html_text.replace("</body>", bridge_script + "</body>", 1)
    else:
        html_text += bridge_script
    response = app.response_class(html_text, mimetype="text/html")
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route('/tencent-dh-css/index.css')
def tencent_digital_human_css():
    """Proxy Tencent demo CSS and adapt it for the guide panel."""
    dh_config = get_tencent_dh_config()
    h5_base_url, _ = parse_tencent_h5_url(dh_config.get("h5AppUrl", ""))
    base_url = h5_base_url or dh_config["sdk_base_url"]
    try:
        display_scale = float(dh_config.get("displayScale", "1.18") or 1.18)
    except Exception:
        display_scale = 1.18
    display_scale = min(1.6, max(0.8, display_scale))
    try:
        display_offset_y = float(dh_config.get("displayOffsetY", "0") or 0)
    except Exception:
        display_offset_y = 0
    display_offset_y = min(120, max(-120, display_offset_y))
    try:
        css_url = base_url + "css/index.css"
        if request.query_string:
            css_url += "?" + request.query_string.decode("utf-8", errors="ignore")
        resp = requests.get(css_url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        css_text = resp.content.decode("utf-8", errors="replace")
        css_text = re.sub(r'@font-face\s*\{[^}]*\}', '', css_text, flags=re.S)

        def abs_asset(match):
            asset_path = match.group(1).strip('"\'')
            return f'url("{base_url}{asset_path}")'

        css_text = re.sub(r'url\((?:["\']?)\./\.\./([^)"\']+)(?:["\']?)\)', abs_asset, css_text)
        css_text += """
html,body,.pc,.wrapper,.wrapper.chat,.loading,.video-area {
  background:#d4d9e1!important;
  background-image:none!important;
}
.pc .wrapper,.wrapper {
  position:absolute!important;inset:0!important;width:100%!important;max-width:none!important;
  height:100%!important;min-height:100%!important;border-radius:0!important;overflow:hidden!important;
  transform:none!important;left:0!important;top:0!important;
}
.video-area,.video-area>div {width:100%!important;height:100%!important;max-width:none!important;overflow:hidden!important;}
.video-area video,.video-area canvas,#ivh-video_html5_api {
  width:100%!important;height:100%!important;max-width:none!important;object-fit:contain!important;
  object-position:center center!important;transform:translateY(__DH_OFFSET_Y__px) scale(__DH_SCALE__)!important;
  transform-origin:center center!important;
}
.header,.header-bg,.btn-exit,.ai-generated,.chat-user,.chat-ai,.chat-marquee,.chat-popup,
.action-wrapper,.audio-action-wrapper,.keyboard-action-wrapper,.asr-text,.asr-wave,.marquee,.mask {
  display:none!important;visibility:hidden!important;pointer-events:none!important;
}
"""
        css_text = css_text.replace("__DH_SCALE__", f"{display_scale:.3f}")
        css_text = css_text.replace("__DH_OFFSET_Y__", f"{display_offset_y:.1f}")
        response = app.response_class(css_text, mimetype="text/css")
        response.headers["Cache-Control"] = "no-store"
        return response
    except Exception as e:
        logger.error(f"腾讯云数字人 CSS 代理失败: {e}")
        return "", 502, {"Content-Type": "text/css; charset=utf-8"}

# ====================== 灵山胜境知识库 ======================
DEFAULT_KB = {
    "简介": "灵山胜境坐落于江苏省无锡市太湖西北部的马山镇，地处秦履峰、青龙山、白虎山三山环抱之间，占地面积约30万平方米，是国家5A级旅游景区、世界佛教论坛永久会址，被誉为'东方佛国'和'太湖佛国'。",
    "历史渊源": "灵山胜境的历史可追溯至1300多年前的唐代贞观年间。玄奘法师西行取经归来，途经马山时见此地'层峦丛翠，曲水净秀，山形酷似印度灵鹫山'，遂命名为'小灵山'。",
    "祥符禅寺": "祥符禅寺是江南名刹，现存遗存有千年银杏、六角古井和江南第一钟（重达12.8吨）。",
    "灵山大佛": "灵山大佛是世界最高露天青铜释迦牟尼立像，通高88米，总用铜量725吨。右手施无畏印，左手施与愿印。",
    "灵山梵宫": "灵山梵宫建筑面积7.2万平方米，被誉为'佛教艺术的卢浮宫'，内部有穹顶天象图、华藏世界琉璃壁画等艺术珍品。",
    "九龙灌浴": "九龙灌浴总高27.5米，每日4-5场表演，再现释迦牟尼诞生时'九龙吐水'的场景。",
    "五印坛城": "五印坛城是藏传佛教风格建筑，金顶红墙，转经廊内设有转经筒，可体验藏传佛教文化。",
    "一日游路线": "经典一日游：南门→灵山大照壁→佛手广场→祥符禅寺→灵山大佛→灵山梵宫→五印坛城→九龙灌浴→出口。",
    "亲子路线": "亲子休闲路线：南门→灵山大照壁拍照→九龙灌浴表演→佛手广场互动→百子戏弥勒→灵山梵宫→观光车返程。建议避开正午，多休息补水。",
    "历史文化路线": "历史文化路线：南门→灵山大照壁→祥符禅寺→灵山大佛→灵山梵宫→五印坛城。适合喜欢佛教文化、建筑艺术和历史讲解的游客。",
    "自然风光路线": "自然风光路线：菩提大道→灵山大佛观景平台→曼飞龙塔园林→太湖远眺点→灵山精舍。适合轻松散步、拍照和欣赏山水景色。",
    "门票": "灵山胜境门票价格：成人票210元，半价票105元（学生、老人），1.4米以下儿童免票。",
    "开放时间": "灵山胜境开放时间为每天07:30-17:00，全年无休。",
    "美食推荐": "灵山美食推荐：梵宫素斋自助（50元/位）、素面套餐（35元/位）。",
    "交通指南": "交通指南：自驾导航'灵山胜境'，沪宁高速无锡北出口下；公交：无锡火车站乘88/89路直达。",
    "游玩贴士": "游玩贴士：穿舒适运动鞋，带相机、充电宝，梵宫内禁止拍照。"
}
_loaded_kb = load_data(KNOWLEDGE_FILE, {})
if not isinstance(_loaded_kb, dict):
    _loaded_kb = {}
LINGSHAN_KB = dict(DEFAULT_KB)
LINGSHAN_KB.update(_loaded_kb)
# 首次运行或知识文件缺少默认条目时，补齐默认知识，同时保留用户自定义内容。
if not os.path.exists(KNOWLEDGE_FILE) or any(key not in _loaded_kb for key in DEFAULT_KB):
    save_data(KNOWLEDGE_FILE, LINGSHAN_KB)

# ====================== 个性化推荐配置 ======================
PERSONALIZATION_OPTIONS = {
    "历史爱好者": {
        "icon": "🏛️", "desc": "喜欢历史文化",
        "route": "历史文化路线",
        "guide_style": "重点讲解玄奘法师与'小灵山'渊源、千年古刹祥符禅寺的历史、佛教造像艺术解析",
        "highlights": ["祥符禅寺千年古刹", "灵山大佛佛教艺术", "灵山梵宫佛教艺术殿堂", "五印坛城藏传佛教文化"]
    },
    "自然风光爱好者": {
        "icon": "🌿", "desc": "喜欢自然风景",
        "route": "自然风光路线",
        "guide_style": "重点讲解菩提大道太湖风光、大佛选址的地理优势、曼飞龙塔园林景观",
        "highlights": ["菩提大道太湖风光", "灵山大佛俯瞰全景", "曼飞龙塔园林景观", "灵山精舍禅意园林"]
    },
    "亲子家庭": {
        "icon": "👨‍👩‍👧", "desc": "带孩子游玩",
        "route": "亲子路线",
        "guide_style": "用生动语言讲述佛教故事，推荐互动体验项目",
        "highlights": ["九龙灌浴动态表演", "摸'天下第一掌'祈福", "百子戏弥勒拍照", "梵宫艺术启蒙"]
    },
    "摄影爱好者": {
        "icon": "📸", "desc": "喜欢拍照打卡",
        "route": "一日游路线",
        "guide_style": "推荐最佳拍摄点位和时间，讲解构图技巧",
        "highlights": ["灵山大佛夕阳拍摄", "九龙灌浴彩虹瞬间", "梵宫穹顶艺术照", "五印坛城倒影"]
    },
    "美食探寻者": {
        "icon": "🍜", "desc": "想品尝美食",
        "route": "一日游路线",
        "guide_style": "重点推荐素斋体验、太湖三白等特色美食",
        "highlights": ["梵宫素斋自助", "素面套餐", "灵山精舍禅意素斋", "马山镇太湖三白"]
    },
    "祈福朝拜": {
        "icon": "🙏", "desc": "祈福许愿",
        "route": "历史文化路线",
        "guide_style": "重点讲解祈福仪轨、佛教文化内涵",
        "highlights": ["抱佛脚祈福", "摸'天下第一掌'", "祥符禅寺撞钟", "五印坛城转经"]
    }
}

# ====================== 赛题导览规划数据 ======================
SCENIC_POIS = [
    {"id": "LS-001", "name": "灵山大照壁", "area": "入口序章", "duration": 20, "tags": ["历史文化", "摄影打卡", "亲子家庭"], "feature": "华夏第一壁，赵朴初先生题写“灵山胜境”，适合作为入园第一处文化讲解点。", "tip": "建议入园后先在照壁与太湖背景合影，快速建立景区整体文化印象。"},
    {"id": "LS-004", "name": "五智门", "area": "中轴门户", "duration": 20, "tags": ["历史文化", "祈福朝拜"], "feature": "五门象征五方五佛，六柱对应六度波罗蜜，是从凡俗进入禅意圣地的界面。", "tip": "适合讲解佛教智慧体系，并引导游客放慢节奏进入核心朝圣区。"},
    {"id": "LS-006", "name": "九龙灌浴", "area": "核心演艺", "duration": 35, "tags": ["亲子家庭", "摄影打卡", "祈福朝拜"], "feature": "总高27.5米，莲花开启、九龙吐水，再现释迦牟尼诞生场景。", "tip": "晴天更容易拍到水雾彩虹，建议提前10分钟到场占位。"},
    {"id": "LS-008", "name": "灵山大佛", "area": "核心地标", "duration": 70, "tags": ["历史文化", "自然风光", "摄影打卡", "祈福朝拜"], "feature": "世界最高露天青铜释迦牟尼立像，通高88米，总用铜量725吨。", "tip": "216级登云道暗合108烦恼与108愿望，推荐讲解手印、抱佛脚与太湖视野。"},
    {"id": "LS-009", "name": "灵山梵宫", "area": "佛教艺术", "duration": 80, "tags": ["历史文化", "亲子家庭", "美食探寻者"], "feature": "建筑面积7.2万平方米，被誉为佛教艺术的卢浮宫，是世界佛教论坛主会场。", "tip": "重点推荐穹顶天象图、华藏世界琉璃壁画和《吉祥颂》演出。"},
    {"id": "LS-010", "name": "五印坛城", "area": "藏传文化", "duration": 45, "tags": ["历史文化", "祈福朝拜", "摄影打卡"], "feature": "金顶红墙、转经廊与曼茶罗壁画，展现藏传佛教文化艺术。", "tip": "建议顺时针绕行并体验转经筒，适合作为安静沉浸式体验点。"},
    {"id": "LS-012", "name": "灵山精舍", "area": "禅意休憩", "duration": 45, "tags": ["自然风光", "美食探寻者"], "feature": "禅意园林与素斋体验点，适合中后段休整和深度慢游。", "tip": "午间或下午安排更舒适，可承接素斋、禅茶、休憩需求。"}
]

ROUTE_PRESETS = {
    "历史文化爱好者": ["灵山大照壁", "五智门", "祥符禅寺", "灵山大佛", "灵山梵宫", "五印坛城"],
    "自然风光爱好者": ["灵山大照壁", "菩提大道", "九龙灌浴", "灵山大佛", "灵山精舍"],
    "亲子家庭": ["灵山大照壁", "九龙灌浴", "佛手广场", "百子戏弥勒", "灵山梵宫"],
    "摄影爱好者": ["灵山大照壁", "九龙灌浴", "灵山大佛", "灵山梵宫", "五印坛城"],
    "美食探寻者": ["灵山梵宫", "灵山精舍", "香月花街", "灵山大佛"],
    "祈福朝拜": ["佛手广场", "祥符禅寺", "灵山大佛", "五印坛城", "九龙灌浴"]
}

def predict_crowd_for_date(target_date):
    stats = tourist_stats or {}
    total_rows = int(stats.get("total_rows", 0) or 0)
    base_daily = max(1, total_rows // 365) if total_rows else 385
    month_factor = float(stats.get("monthly_factors", {}).get(str(target_date.month), 1))
    weekday_factor = float(stats.get("weekday_factors", {}).get(str(target_date.weekday()), 1))
    predicted = int(base_daily * month_factor * weekday_factor)
    if predicted < base_daily * 0.8:
        level, label = "low", "宽松"
    elif predicted < base_daily * 1.2:
        level, label = "medium", "适中"
    elif predicted < base_daily * 1.6:
        level, label = "high", "较挤"
    else:
        level, label = "peak", "拥挤"
    return {"predicted": predicted, "level": level, "label": label, "month_factor": round(month_factor, 3), "weekday_factor": round(weekday_factor, 3)}

def build_smart_itinerary(preference, hours, group_size, visit_date):
    preference = preference if preference in ROUTE_PRESETS else "历史文化爱好者"
    hours = max(2.0, min(8.0, float(hours or 5)))
    group_size = max(1, int(group_size or 1))
    try:
        target_date = datetime.datetime.strptime(visit_date, "%Y-%m-%d").date() if visit_date else datetime.date.today()
    except Exception:
        target_date = datetime.date.today()
    crowd = predict_crowd_for_date(target_date)
    poi_map = {p["name"]: p for p in SCENIC_POIS}
    route = []
    used_minutes = 0
    limit_minutes = int(hours * 60)
    for name in ROUTE_PRESETS[preference]:
        poi = poi_map.get(name)
        if not poi:
            poi = {"name": name, "area": "推荐节点", "duration": 30, "feature": LINGSHAN_KB.get(name, "景区重点体验点。"), "tip": "结合现场导览牌和数字人讲解游览。"}
        if used_minutes + poi["duration"] <= limit_minutes or len(route) < 3:
            route.append(poi)
            used_minutes += poi["duration"]
    if crowd["level"] in ("high", "peak"):
        avoid_tip = "预计客流偏高，建议8:00-9:00入园，先游灵山大佛和梵宫，10:30后错峰前往九龙灌浴。"
    elif crowd["level"] == "low":
        avoid_tip = "预计客流宽松，可按中轴线从南门顺游，适合增加拍照和深度讲解停留。"
    else:
        avoid_tip = "预计客流适中，建议上午完成核心地标，午后安排梵宫、精舍等室内与休憩点。"
    budget = 210 * group_size
    if preference == "美食探寻者":
        budget += 50 * group_size
    elif group_size >= 3:
        budget += 35 * group_size
    return {
        "preference": preference, "visit_date": target_date.isoformat(), "hours": hours,
        "group_size": group_size, "crowd": crowd, "route": route, "used_minutes": used_minutes,
        "budget": budget, "avoid_tip": avoid_tip,
        "guide_focus": PERSONALIZATION_OPTIONS.get(preference, {}).get("guide_style", "结合景点历史、文化内涵和现场体验进行讲解。"),
        "data_basis": "基于赛题资料包景点结构化数据、灵山历史文化指南与14万条游客行为数据。"
    }

# ====================== 角色感知导航栏 ======================
def get_nav_bar(active=None):
    """导航栏 — 中国红+金色主题，透明→纯白滚动过渡，所有页面统一"""
    user = get_login_user()
    is_admin = (user == "admin")
    path = request.path

    NAV_CSS = '''
    <style>
    body{padding-top:88px;}
    .lingshan-nav{position:fixed;top:0;left:0;right:0;z-index:1000;
      padding:16px 40px;display:flex;justify-content:space-between;align-items:center;
      transition:all 0.4s ease;font-family:"Noto Serif SC",serif;}
    .lingshan-nav.transparent{background:rgba(251,247,239,0.94);backdrop-filter:blur(10px);
      border-bottom:1px solid var(--nav-border,rgba(139,0,0,0.08));
      box-shadow:0 6px 18px rgba(44,28,10,0.035);}
    .lingshan-nav.solid{background:rgba(251,247,239,0.96);backdrop-filter:blur(12px);
      border-bottom:1px solid var(--nav-border,rgba(139,0,0,0.08));
      box-shadow:0 6px 18px rgba(44,28,10,0.035);}
    .lingshan-nav .brand{font-size:18px;letter-spacing:6px;font-weight:500;
      text-decoration:none;transition:color 0.3s;}
    .lingshan-nav.transparent .brand{color:var(--red-deep,#8B0000);text-shadow:none;}
    .lingshan-nav.solid .brand{color:var(--red-deep,#8B0000);}
    .lingshan-nav .nav-links{display:flex;gap:28px;align-items:center;}
    .lingshan-nav .nav-link{text-decoration:none;font-size:14px;letter-spacing:2px;
      padding:4px 0;transition:all 0.25s;position:relative;}
    .lingshan-nav.transparent .nav-link{color:var(--text-secondary,#6B6B6B);}
    .lingshan-nav.solid .nav-link{color:var(--text-secondary,#6B6B6B);}
    .lingshan-nav .nav-link:hover{color:var(--gold-primary,#C9A96E);}
    .lingshan-nav .nav-link.active{color:var(--gold-primary,#C9A96E);font-weight:600;}
    .lingshan-nav .nav-link.active::after{content:"";position:absolute;bottom:0;left:0;
      width:100%;height:2px;background:var(--gold-primary,#C9A96E);}
    .lingshan-nav .user-badge{display:flex;align-items:center;gap:10px;}
    .lingshan-nav .user-avatar{width:36px;height:36px;border-radius:50%;
      background:var(--gold-light,#E8D5A3);color:var(--red-deep,#8B0000);
      display:flex;align-items:center;justify-content:center;
      font-size:16px;font-weight:600;}
    @media(max-width:768px){
      body{padding-top:72px;}
      .lingshan-nav{padding:12px 20px;}
      .lingshan-nav .nav-links{gap:16px;}
      .lingshan-nav .nav-link{font-size:12px;letter-spacing:1px;}
      .lingshan-nav .brand{font-size:15px;letter-spacing:4px;}
    }
    </style>
    '''

    def nav_link(url, label, is_exact=False):
        if is_exact:
            is_active = (path == url)
        else:
            is_active = (path == url or (url != '/' and path.startswith(url)))
        cls = 'nav-link'
        if is_active:
            cls += ' active'
        return f'<a href="{url}" class="{cls}">{label}</a>'

    brand_text = '灵 山 胜 境'
    if is_admin:
        brand_text = '灵 山 · 管 理'

    if not user:
        links = [
            nav_link('/', '首页', is_exact=True),
            nav_link('/guide', 'AI 导览'),
            nav_link('/services', '景区服务'),
            nav_link('/smart-plan', '智游规划'),
            nav_link('/predict', '客流预测'),
            nav_link('/my', '登录/注册'),
        ]
    elif is_admin:
        links = [
            nav_link('/admin', '数据总览', is_exact=True),
            nav_link('/admin/knowledge', '知识库'),
            nav_link('/admin/analytics', '游客分析'),
            nav_link('/admin/report', '数据报告'),
            nav_link('/admin/orders', '门票订单'),
            nav_link('/admin/avatar', '形象配置'),
            nav_link('/admin/users', '用户管理'),
            nav_link('/admin/announcements', '公告管理'),
            nav_link('/', '游客首页', is_exact=True),
            nav_link('/do-logout', '退出'),
        ]
    else:
        links = [
            nav_link('/', '首页', is_exact=True),
            nav_link('/guide', 'AI 导览'),
            nav_link('/services', '景区服务'),
            nav_link('/smart-plan', '智游规划'),
            nav_link('/dashboard', '数据大屏'),
            nav_link('/predict', 'AI 预测'),
            nav_link('/dynamic', '游客动态'),
            nav_link('/my', '我的'),
        ]

    user_badge_html = ''
    if user and not is_admin:
        info = account_list.get(user, {})
        avatar_display = info.get('avatar', '1')
        display_name = info.get('name', user)
        user_badge_html = f'''
        <div class="user-badge">
          <a href="/my" style="text-decoration:none;display:flex;align-items:center;gap:8px;">
            <span class="user-avatar">{avatar_display}</span>
            <span style="font-size:13px;color:var(--text-secondary);">{display_name}</span>
          </a>
        </div>'''

    return f'''
{NAV_CSS}
<nav class="lingshan-nav transparent" id="lingshanNav">
  <a href="/" class="brand">{brand_text}</a>
  <div class="nav-links">
    {''.join(links)}
  </div>
  {user_badge_html}
</nav>
<script>
(function(){{
  var nav=document.getElementById('lingshanNav');
  if(!nav)return;
  function updateNav(){{
    if(window.scrollY>60){{nav.classList.remove('transparent');nav.classList.add('solid');}}
    else{{nav.classList.add('transparent');nav.classList.remove('solid');}}
  }}
  window.addEventListener('scroll',updateNav);
  if(window.location.pathname!=='/'){{nav.classList.remove('transparent');nav.classList.add('solid');}}
  updateNav();
}})();
    </script>
    '''

def get_admin_tabs(active):
    tabs = [
        ("/admin", "数据总览"),
        ("/admin/analytics", "游客分析"),
        ("/admin/knowledge", "知识库"),
        ("/admin/report", "数据报告"),
        ("/admin/orders", "门票订单"),
        ("/admin/avatar", "数字人"),
        ("/admin/announcements", "公告管理"),
        ("/admin/users", "用户管理"),
    ]
    links = []
    for href, label in tabs:
        cls = "admin-tab active" if active == href else "admin-tab"
        links.append(f'<a class="{cls}" href="{href}">{label}</a>')
    return f'''
<div class="admin-tabs-wrap">
  <div class="admin-tabs">{''.join(links)}</div>
</div>
'''

def get_admin_page_css():
    return '''
.admin-page{max-width:1220px;margin:0 auto;padding:18px 24px 56px}
.admin-hero{background:linear-gradient(135deg,var(--red-deep),var(--red-primary));color:#fff;padding:22px 28px;border-radius:10px;margin-bottom:18px;display:flex;justify-content:space-between;align-items:center;gap:16px}
.admin-hero h2{margin:0;font-size:22px;letter-spacing:2px;font-weight:500}
.admin-hero p{margin:6px 0 0;color:rgba(255,255,255,.78);font-size:13px;line-height:1.8}
.admin-hero a{color:#fff;text-decoration:none;padding:8px 14px;background:rgba(255,255,255,.18);border-radius:6px;white-space:nowrap}
.admin-card{background:#fff;border:1px solid var(--warm-border);border-radius:10px;box-shadow:0 4px 16px rgba(44,28,10,.045)}
@media(max-width:768px){.admin-page{padding:12px 12px 40px}.admin-hero{display:block}.admin-hero a{display:inline-block;margin-top:12px}}
'''


# ====================== 工具方法 ======================
def get_login_user():
    user = session.get("login_user")
    if user and user in account_list:
        return user
    return None


def is_admin():
    """判断当前用户是否为管理员"""
    return get_login_user() == "admin"


def require_admin(f):
    """装饰器：要求管理员身份，否则重定向到登录页"""
    @functools.wraps(f)
    def decorated(*args, **kwargs):
        if not is_admin():
            return redirect("/my")
        return f(*args, **kwargs)
    return decorated


def load_tourist_stats():
    """加载游客统计数据缓存（纯JSON，快速启动）"""
    stats = load_data(TOURIST_STATS_FILE, None)
    if stats is None:
        logger.warning("tourist_stats.json 不存在，请先运行预计算脚本生成缓存")
        stats = {}
    return stats


def regenerate_tourist_stats(excel_path=None):
    """重新生成统计数据缓存（需要pandas，一次性操作）
    用法: python -c \"from A import regenerate_tourist_stats; regenerate_tourist_stats()\"
    """
    import pandas as pd
    if excel_path is None:
        possible_paths = [
            "C:/Users/赵研均/Desktop/renjianbeisaiti/示范景区公开资料包/景点景区旅游数据行为分析数据.xlsx",
            os.path.join(BASE_DIR, "lingshan_data", "景点景区旅游数据行为分析数据.xlsx"),
        ]
        excel_path = None
        for p in possible_paths:
            if os.path.exists(p):
                excel_path = p
                break
    if excel_path is None:
        logger.error("未找到Excel数据集文件")
        return None
    df = pd.read_excel(excel_path)
    logger.info(f"从 {excel_path} 加载 {len(df)} 行数据")
    stats = _compute_tourist_stats(df)
    save_data(TOURIST_STATS_FILE, stats)
    logger.info(f"统计数据已缓存: {len(stats)} keys")
    return stats


def _compute_tourist_stats(df):
    """从DataFrame计算统计数据（需要pandas）"""
    import pandas as pd
    import numpy as np
    df['month'] = df['visit_date'].dt.month
    df['weekday'] = df['visit_date'].dt.dayofweek
    monthly_visits = df['month'].value_counts().to_dict()
    for m in range(1, 13):
        if m not in monthly_visits:
            monthly_visits[m] = 0
    monthly_visits = dict(sorted(monthly_visits.items()))
    weekday_dist = df['weekday'].value_counts().to_dict()
    for w in range(7):
        if w not in weekday_dist:
            weekday_dist[w] = 0
    weekday_dist = dict(sorted(weekday_dist.items()))
    avg_monthly = sum(monthly_visits.values()) / 12
    monthly_factors = {str(k): round(v / avg_monthly, 3) for k, v in monthly_visits.items()}
    avg_weekday = sum(weekday_dist.values()) / 7
    weekday_factors = {str(k): round(v / avg_weekday, 3) for k, v in weekday_dist.items()}
    df['age_group'] = pd.cut(df['age'], bins=[0,18,30,45,60,100], labels=['<18','18-30','30-45','45-60','>60'])
    age_cost = df.groupby('age_group', observed=False)['total_cost'].mean().round(0).to_dict()
    satisfaction_by_type = df.groupby('attraction_type')['satisfaction'].mean().round(2).to_dict()
    stay_by_type = df.groupby('attraction_type')['stay_duration'].mean().round(2).to_dict()
    gender_dist = df['gender'].value_counts().to_dict()
    return {
        'total_rows': int(len(df)),
        'total_tourists': int(df['tourist_id'].nunique()),
        'monthly_visits': {str(k): int(v) for k, v in monthly_visits.items()},
        'monthly_factors': monthly_factors,
        'weekday_distribution': {str(k): int(v) for k, v in weekday_dist.items()},
        'weekday_factors': weekday_factors,
        'age_cost': {str(k): float(v) if not pd.isna(v) else 0 for k, v in age_cost.items()},
        'satisfaction_by_type': {str(k): float(v) for k, v in satisfaction_by_type.items()},
        'stay_by_type': {str(k): float(v) for k, v in stay_by_type.items()},
        'gender_distribution': {str(k): int(v) for k, v in gender_dist.items()},
        'avg_group_size': round(float(df['group_size'].mean()), 2),
        'avg_total_cost': round(float(df['total_cost'].mean()), 0),
        'peak_months': [str(k) for k, v in sorted(monthly_visits.items(), key=lambda x: x[1], reverse=True)[:3]],
        'off_peak_months': [str(k) for k, v in sorted(monthly_visits.items(), key=lambda x: x[1])[:3]],
        'max_monthly': int(max(monthly_visits.values())),
        'min_monthly': int(min(monthly_visits.values())),
    }


def search_local_knowledge(query):
    query = (query or "").strip()
    query_lower = query.lower()
    if any(word in query for word in ("亲子", "孩子", "小朋友", "带娃", "儿童")) and any(word in query for word in ("路线", "推荐", "怎么玩", "游")):
        return LINGSHAN_KB.get("亲子路线") or DEFAULT_KB.get("亲子路线")
    if any(word in query for word in ("历史", "文化")) and any(word in query for word in ("路线", "推荐", "怎么玩", "游")):
        return LINGSHAN_KB.get("历史文化路线") or DEFAULT_KB.get("历史文化路线")
    if any(word in query for word in ("自然", "风光", "拍照", "摄影")) and any(word in query for word in ("路线", "推荐", "怎么玩", "游")):
        return LINGSHAN_KB.get("自然风光路线") or DEFAULT_KB.get("自然风光路线")
    if ("大佛" in query and any(word in query for word in ("多高", "高度", "几米"))) or "88米" in query:
        return LINGSHAN_KB.get("灵山大佛")
    if any(word in query for word in ("票价", "门票", "多少钱", "价格")):
        return LINGSHAN_KB.get("门票")
    if any(word in query for word in ("路线", "怎么玩", "一日游", "游览")):
        return LINGSHAN_KB.get("一日游路线") or DEFAULT_KB.get("一日游路线")
    for key, value in LINGSHAN_KB.items():
        if key in query or key in query_lower:
            return value
    query_terms = [term for term in re.split(r"[\s,，。！？?、;；]+", query_lower) if len(term) >= 2]
    for key, value in LINGSHAN_KB.items():
        key_lower = str(key).lower()
        if key_lower in query_lower or query_lower in key_lower:
            return value
        if any(term in key_lower for term in query_terms):
            return value
    return None


def call_baidu_api(query, session_id):
    """调用百度千帆AppBuilder API，支持数字人智能体（使用SSE流式调用）"""
    try:
        # 第一步：创建或获取会话ID
        if session_id not in user_conversations:
            conv_url = "https://qianfan.baidubce.com/v2/app/conversation"
            logger.info(f"创建新会话, app_id={APP_ID}")
            conv_res = requests.post(conv_url, headers=HEADERS, json={"app_id": APP_ID}, timeout=10)
            logger.info(f"创建会话响应: status={conv_res.status_code}, body={conv_res.text[:300]}")
            if conv_res.status_code == 200:
                conv_json = conv_res.json()
                conversation_id = conv_json.get("conversation_id")
                if conversation_id:
                    user_conversations[session_id] = conversation_id
                    save_data(CONVERSATIONS_FILE, user_conversations)
                    logger.info(f"会话创建成功: {conversation_id}")
                else:
                    logger.error(f"响应中无conversation_id: {conv_json}")
                    return None
            else:
                logger.error(f"创建会话失败: {conv_res.status_code} {conv_res.text}")
                return None

        conversation_id = user_conversations.get(session_id)
        if not conversation_id:
            logger.error("无法获取conversation_id")
            return None

        # 第二步：使用SSE流式调用发送对话请求
        # 数字人智能体需要流式调用，因为内部有function_call等异步操作
        enhanced_query = f"你是灵山胜境的专业导游'小灵'，请用亲切、热情的语气回答游客问题（150字以内，可使用emoji）：{query}"

        run_url = "https://qianfan.baidubce.com/v2/app/conversation/runs"
        payload = {
            "app_id": APP_ID,
            "conversation_id": conversation_id,
            "query": enhanced_query,
            "stream": AGENT_STREAMING_ENABLED  # 数字人智能体必须使用流式调用
        }
        logger.info(f"发送SSE流式对话请求: query={enhanced_query[:80]}...")

        run_res = requests.post(run_url, headers=HEADERS, json=payload, timeout=120, stream=True)
        logger.info(f"SSE响应状态: {run_res.status_code}")

        if run_res.status_code != 200:
            logger.error(f"对话请求失败: {run_res.status_code} {run_res.text[:500]}")
            return None

        # 第三步：解析SSE流式响应，提取最终答案
        answer_text = ""
        oral_text = ""  # 数字人口播文本
        full_chunks = []  # 调试用

        for line in run_res.iter_lines(decode_unicode=True):
            if not line:
                continue

            # SSE格式: "data: {json}"
            if line.startswith("data: "):
                data_str = line[6:]  # 去掉 "data: " 前缀
                if data_str == "[DONE]":
                    logger.info("SSE流结束 [DONE]")
                    break

                try:
                    data = json.loads(data_str)
                    full_chunks.append(data)

                    # 检查是否是最终完成
                    is_completion = data.get("is_completion", False)

                    # 提取answer文本（不断累加）
                    chunk_answer = data.get("answer", "")
                    if chunk_answer:
                        answer_text, _ = append_stream_text(answer_text, chunk_answer)

                    # 检查events中的数字人口播文本 oral_text
                    events = data.get("content", [])
                    if isinstance(events, list):
                        for event in events:
                            if not isinstance(event, dict):
                                continue
                            if not is_text_stream_event(event):
                                continue
                            content_type = event.get("content_type", "")
                            event_type = event.get("event_type", "")

                            # 数字人口播文本
                            if content_type == "oral_text":
                                oral = extract_stream_text(event)
                                if oral:
                                    oral_text, oral_delta = append_stream_text(oral_text, oral)
                                    if oral_delta:
                                        logger.info(f"获取到数字人口播文本: {oral_delta[:100]}...")

                            # 普通文本回答
                            if content_type == "text" or event_type == "ChatAgent":
                                t = extract_stream_text(event)
                                if t:
                                    answer_text, _ = append_stream_text(answer_text, t)

                    if is_completion:
                        logger.info("SSE流完整结束")
                        break

                except json.JSONDecodeError as e:
                    logger.warning(f"SSE JSON解析失败: {e}, data={data_str[:200]}")
                    continue

        # 第四步：确定最终回答
        final_answer = ""

        # 优先使用数字人口播文本
        if oral_text:
            final_answer = oral_text
            logger.info(f"使用数字人口播文本: {final_answer[:100]}...")

        # 其次使用累加的answer
        if not final_answer and answer_text:
            final_answer = answer_text
            logger.info(f"使用累加answer: {final_answer[:100]}...")

        # 尝试从chunks中提取
        if not final_answer:
            for chunk in full_chunks:
                ans = chunk.get("answer", "")
                if ans:
                    final_answer = ans
                    break

        # 从events的oral_text中提取
        if not final_answer:
            for chunk in full_chunks:
                for event in chunk.get("content", []):
                    if isinstance(event, dict):
                        if event.get("content_type") == "oral_text":
                            outputs = event.get("outputs", {})
                            if isinstance(outputs, dict):
                                text_info = outputs.get("text", {})
                                if isinstance(text_info, dict):
                                    final_answer = text_info.get("text", "")
                                else:
                                    final_answer = str(text_info)
                            if final_answer:
                                break
                if final_answer:
                    break

        if not final_answer:
            for chunk in full_chunks:
                extracted = ""
                for event in chunk.get("content", []):
                    if is_text_stream_event(event):
                        extracted, _ = append_stream_text(extracted, extract_stream_text(event))
                extracted = extracted or clean_stream_text(chunk.get("answer", ""))
                if extracted:
                    final_answer = extracted
                    break

        if final_answer:
            # 清理可能的markdown/html标签
            final_answer = final_answer.strip()
            logger.info(f"最终回答: {final_answer[:100]}...")
            return {"answer": final_answer, "oral_text": oral_text if oral_text else final_answer}
        else:
            # 调试：记录完整响应
            logger.warning(f"未能提取到回答, chunks数量={len(full_chunks)}")
            if full_chunks:
                logger.warning(f"第一个chunk keys: {list(full_chunks[0].keys())}")
                logger.warning(f"最后一个chunk: {json.dumps(full_chunks[-1], ensure_ascii=False)[:500]}")
            return None

    except requests.exceptions.Timeout:
        logger.error("百度API请求超时")
        return None
    except requests.exceptions.ConnectionError as e:
        logger.error(f"百度API连接错误: {e}")
        return None
    except Exception as e:
        logger.error(f"百度API错误: {e}", exc_info=True)
        return None


def get_ai_reply(query, session_id):
    """获取AI回复，返回 {"answer": str, "oral_text": str} 格式的dict"""
    local_answer = search_local_knowledge(query)
    if local_answer:
        result = {"answer": local_answer, "oral_text": local_answer}
        set_cached_reply(query, result)
        return result
    cached_answer = get_cached_reply(query)
    if cached_answer:
        return cached_answer
    ai_answer = call_baidu_api(query, session_id)
    if ai_answer:
        result = {"answer": ai_answer.get("answer", ""), "oral_text": ai_answer.get("oral_text", "")}
        set_cached_reply(query, result)
        return result
    fallback = "🏔️ 您好！我是灵山胜境AI导游小灵。您可以问我：🎫门票价格、🗺️游览路线、🏛️灵山大佛、🕍梵宫、🌊九龙灌浴等问题～"
    return {"answer": fallback, "oral_text": fallback}


def json_stream_line(payload):
    return json.dumps(payload, ensure_ascii=False) + "\n"


def record_chat(query, answer):
    uid = get_login_user() if get_login_user() else "guest"
    chat_records.append({
        "uid": uid,
        "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
        "q": (query or "")[:50],
        "a": (answer or "")[:100]
    })
    save_data(CHAT_RECORDS_FILE, chat_records)


def ensure_baidu_conversation(session_id):
    if session_id in user_conversations:
        return user_conversations.get(session_id)

    conv_url = "https://qianfan.baidubce.com/v2/app/conversation"
    conv_res = requests.post(conv_url, headers=HEADERS, json={"app_id": APP_ID}, timeout=10)
    if conv_res.status_code != 200:
        logger.error(f"create conversation failed: {conv_res.status_code} {conv_res.text[:300]}")
        return None

    conversation_id = conv_res.json().get("conversation_id")
    if conversation_id:
        user_conversations[session_id] = conversation_id
        save_data(CONVERSATIONS_FILE, user_conversations)
    return conversation_id


def iter_baidu_api_stream(query, session_id):
    conversation_id = ensure_baidu_conversation(session_id)
    if not conversation_id:
        return

    enhanced_query = f"你是灵山胜境的专业导游“小灵”，请用亲切、热情的语气回答游客问题，50字以内，可以使用emoji：{query}"
    payload = {
        "app_id": APP_ID,
        "conversation_id": conversation_id,
        "query": enhanced_query,
        "stream": True
    }

    run_url = "https://qianfan.baidubce.com/v2/app/conversation/runs"
    run_res = requests.post(run_url, headers=HEADERS, json=payload, timeout=120, stream=True)
    if run_res.status_code != 200:
        logger.error(f"stream conversation failed: {run_res.status_code} {run_res.text[:500]}")
        return

    answer_text = ""
    oral_text = ""
    event_text = ""

    for line in run_res.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data: "):
            continue

        data_str = line[6:]
        if data_str == "[DONE]":
            break

        try:
            data = json.loads(data_str)
        except json.JSONDecodeError:
            logger.warning(f"stream json parse failed: {data_str[:200]}")
            continue

        chunk_answer = data.get("answer", "")
        if chunk_answer:
            answer_text, answer_delta = append_stream_text(answer_text, chunk_answer)
            if answer_delta:
                yield {"delta": answer_delta}

        events = data.get("content", [])
        if isinstance(events, list):
            for event in events:
                if not isinstance(event, dict):
                    continue
                if not is_text_stream_event(event):
                    continue
                content_type = event.get("content_type", "")
                event_type = event.get("event_type", "")
                if content_type == "oral_text":
                    oral = extract_stream_text(event)
                    if oral:
                        oral_text, _ = append_stream_text(oral_text, oral)
                if content_type == "text" or event_type == "ChatAgent":
                    t = extract_stream_text(event)
                    if t:
                        event_text, _ = append_stream_text(event_text, t)
                if content_type not in {"oral_text", "text"} and event_type != "ChatAgent":
                    t = extract_stream_text(event)
                    if t:
                        event_text, _ = append_stream_text(event_text, t)

        if data.get("is_completion", False):
            break

    final_answer = (oral_text or answer_text or event_text).strip()
    if final_answer:
        yield {"done": True, "answer": final_answer, "oral_text": oral_text or final_answer}


def get_tips_for_preference(preference):
    tips = {
        "历史爱好者": "建议上午9点前入园，先去祥符禅寺听历史讲解，人少体验好。",
        "自然风光爱好者": "建议下午登灵山大佛，可欣赏太湖日落，景色绝美。",
        "亲子家庭": "景区内有婴儿车租赁，带小朋友建议乘坐观光车。",
        "摄影爱好者": "最佳拍摄时间：清晨6-8点、傍晚4-6点，光线柔和。",
        "美食探寻者": "梵宫素斋需要提前预约，建议11点前到达。",
        "祈福朝拜": "可以在景区内请香，心诚则灵，随喜功德。"
    }
    return tips.get(preference, "祝您游览愉快！")


# ====================== 欢迎首页（滚动式） ======================
@app.route('/')
def landing():
    login_user = get_login_user()
    return render_template_string('''
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>灵山胜境 · 东方佛国</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}

/* ===== Hero 全屏海报 ===== */
.hero{position:relative;width:100%;min-height:100vh;display:block;overflow:hidden;background:#fff;padding:104px 24px 56px}
.hero-bg{position:relative;z-index:1;width:min(1180px,100%);height:clamp(340px,55vw,610px);margin:0 auto;overflow:hidden;border-radius:8px;border:1px solid var(--warm-border);box-shadow:0 14px 36px rgba(44,28,10,0.10);background:#f5f0e8}
.hero-bg > img{display:none}
.hero-slide{position:absolute;inset:0;opacity:0;transition:opacity 0.75s ease}
.hero-slide.active{opacity:1}
.hero-slide img{width:100%;height:100%;object-fit:cover;display:block}
.hero-dots{position:relative;z-index:3;display:flex;gap:10px;justify-content:center;margin:-36px auto 42px}
.hero-dot{width:34px;height:3px;border:0;background:rgba(255,255,255,0.72);cursor:pointer;padding:0;box-shadow:0 1px 4px rgba(0,0,0,0.18)}
.hero-dot.active{background:var(--gold-primary)}
.slide-arrow{position:absolute;top:50%;z-index:4;width:38px;height:38px;border:1px solid rgba(255,255,255,.66);border-radius:50%;background:rgba(44,28,10,.28);color:#fff;font-size:28px;line-height:34px;display:flex;align-items:center;justify-content:center;cursor:pointer;box-shadow:0 4px 12px rgba(0,0,0,.16)}
.slide-arrow:hover{background:rgba(139,0,0,.72)}
.slide-arrow.prev{left:18px}.slide-arrow.next{right:18px}
.hero-overlay{display:none}
.hero-content{position:relative;z-index:2;text-align:center;color:var(--text-primary);padding:0 20px;max-width:860px;margin:0 auto}
.hero-kv{font-size:13px;letter-spacing:5px;color:var(--gold-dark);margin-bottom:16px;text-transform:uppercase}
.hero-title{font-size:clamp(32px,5vw,58px);font-weight:400;line-height:1.28;letter-spacing:8px;margin-bottom:20px}
.hero-title .em{color:#C9A96E;font-weight:700}
.hero-desc{font-size:clamp(14px,2vw,17px);color:var(--text-secondary);line-height:2.1;letter-spacing:2px;max-width:640px;margin:0 auto 32px}
.hero-cta{display:flex;gap:16px;justify-content:center;flex-wrap:wrap}
.hero .btn-white-outline{color:var(--red-primary);border-color:var(--red-primary)}
.hero .btn-white-outline:hover{background:var(--red-primary);color:#fff}
.hero-scroll{display:none}
.hero-scroll::after{content:"";display:block;width:1px;height:40px;background:rgba(255,255,255,0.25);margin:10px auto 0}
@keyframes bob{0%,100%{transform:translateX(-50%) translateY(0)}50%{transform:translateX(-50%) translateY(8px)}}

/* ===== 官网实景轮播 ===== */
.photo-carousel{background:#fff;padding-top:40px}
.carousel-shell{position:relative;max-width:1120px;margin:0 auto;overflow:hidden;border-radius:8px;border:1px solid var(--warm-border);box-shadow:0 10px 30px rgba(44,28,10,0.08);background:#fff}
.carousel-track{display:flex;transition:transform 0.65s ease}
.carousel-slide{min-width:100%;position:relative;aspect-ratio:16/7;background:#eee}
.carousel-slide img{width:100%;height:100%;object-fit:cover;display:block}
.carousel-caption{position:absolute;left:36px;bottom:28px;color:#fff;text-shadow:0 2px 8px rgba(0,0,0,0.38)}
.carousel-caption strong{display:block;font-size:24px;font-weight:500;letter-spacing:4px;margin-bottom:6px}
.carousel-caption span{font-size:13px;letter-spacing:2px;color:rgba(255,255,255,0.82)}
.carousel-dots{position:absolute;right:30px;bottom:28px;display:flex;gap:9px}
.carousel-dot{width:28px;height:3px;border:0;background:rgba(255,255,255,0.42);cursor:pointer;padding:0}
.carousel-dot.active{background:var(--gold-primary)}
.carousel-shell,.hero-bg{touch-action:pan-y;overscroll-behavior:contain}

/* ===== 景区亮点卡片 ===== */
.spots{background:var(--warm-white)}
.spot-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:24px}
.spot-card{position:relative;border-radius:8px;overflow:hidden;aspect-ratio:4/3;cursor:pointer}
.spot-card img{width:100%;height:100%;object-fit:cover;transition:transform 0.8s ease}
.spot-card:hover img{transform:scale(1.05)}
.spot-overlay{position:absolute;inset:0;background:linear-gradient(0deg,rgba(139,0,0,0.75) 0%,transparent 55%)}
.spot-info{position:absolute;bottom:0;left:0;right:0;padding:28px 24px;color:#fff}
.spot-info h3{font-size:20px;font-weight:500;letter-spacing:3px;margin-bottom:6px}
.spot-info p{font-size:13px;color:rgba(255,255,255,0.75);line-height:1.6}

/* ===== 统计数字 ===== */
.stat-num{font-size:48px;color:#C9A96E;font-weight:300;letter-spacing:2px}
.stat-num span{font-size:16px}
.stat-label{font-size:13px;color:var(--text-muted);letter-spacing:2px;margin-top:8px}

@media(max-width:768px){
  .hero{min-height:auto;padding:88px 14px 42px}
  .hero-bg{height:58vw;min-height:240px}
  .hero-dots{margin:-30px auto 34px}
  .hero-title{letter-spacing:4px}
  .hero-kv{letter-spacing:3px}
  .carousel-slide{aspect-ratio:4/3}
  .carousel-caption{left:18px;bottom:20px}
  .carousel-caption strong{font-size:18px}
  .spot-grid{grid-template-columns:1fr}
  .hero-cta{flex-direction:column;align-items:center}
}
</style>
</head>
<body>

<!-- 导航栏 -->
{{nav|safe}}
<style>body{padding-top:0!important}</style>

<!-- Hero 海报 -->
<section class="hero">
  <div class="hero-bg" id="heroCarousel">
    <div class="hero-slide active"><img src="https://nwzimg.wezhan.cn/contents/sitefiles2069/10345210/images/52555881.jpg" alt="灵山官方宣传图"></div>
    <div class="hero-slide"><img src="https://nwzimg.wezhan.cn/contents/sitefiles2069/10345210/images/52269999.jpg" alt="灵山山水景观"></div>
    <div class="hero-slide"><img src="https://nwzimg.wezhan.cn/contents/sitefiles2069/10345210/images/52552188.jpg" alt="灵山自然风光"></div>
    <div class="hero-slide"><img src="https://nwzimg.wezhan.cn/contents/sitefiles2069/10345210/images/52269997.jpg" alt="灵山云海风光"></div>
    <div class="hero-slide"><img src="https://nwzimg.wezhan.cn/contents/sitefiles2069/10345210/images/52555880.jpg" alt="灵山旅游风光"></div>
    <img src="https://nwzimg.wezhan.cn/contents/sitefiles2069/10345210/images/52555881.jpg"
         alt="灵山大佛"
         onerror="this.style.display='none'">
  </div>
  <div class="hero-dots" aria-label="首页实景轮播切换"></div>
  <div class="hero-buddha" aria-hidden="true"></div>
  <div class="hero-overlay"></div>
  <div class="hero-content fade-in" id="heroText">
    <div class="hero-kv">J I A N G S U  &nbsp;·&nbsp; W U X I  &nbsp;·&nbsp; L I N G S H A N</div>
    <h1 class="hero-title">东方<span class="em">佛国</span><br>灵山胜境</h1>
    <p class="hero-desc">
      太湖之滨 · 三山环抱<br>
      千年古刹祥符禅寺 · 八十八米灵山大佛<br>
      世界佛教论坛永久会址
    </p>
    <div class="hero-cta">
      <a href="/services" class="btn btn-gold">立即预约门票</a>
      <a href="/guide" class="btn btn-white-outline">AI 智慧导览</a>
      <a href="/smart-plan" class="btn btn-white-outline">智游规划</a>
    </div>
  </div>
  <div class="hero-scroll" onclick="document.getElementById('intro').scrollIntoView()">
    向下探索
  </div>
</section>

<!-- 简介 -->
<section class="section" id="intro" style="background:#fff">
  <div class="section-label fade-in">东 方 佛 国</div>
  <h2 class="section-title fade-in">灵 山 胜 境</h2>
  <div class="section-line fade-in"></div>
  <p class="fade-in" style="max-width:700px;margin:0 auto;text-align:center;font-size:15px;line-height:2.2;color:var(--text-secondary);letter-spacing:1px">
    灵山胜境坐落于<strong style="color:var(--text-primary)">江苏省无锡市太湖西北部</strong>的马山镇，<br>
    地处秦履峰、青龙山、白虎山三山环抱之间，占地面积约<strong style="color:var(--text-primary)">30万平方米</strong>。<br><br>
    这里是国家<strong style="color:var(--red-primary)">5A级旅游景区</strong>、世界佛教论坛永久会址，<br>
    被誉为<strong style="color:var(--red-primary)">"东方佛国"</strong>和<strong style="color:var(--red-primary)">"太湖佛国"</strong>。<br><br>
    历史可追溯至<strong style="color:var(--text-primary)">1300多年前</strong>的唐代贞观年间，<br>
    玄奘法师西行取经归来，途经此地见山形酷似印度灵鹫山，<br>
    遂命名为<strong style="color:var(--red-primary)">"小灵山"</strong>，从此佛光普照，梵音不绝。
  </p>
</section>

<!-- 景区亮点 -->
<!-- 官网实景轮播 -->
<section class="section photo-carousel" style="display:none">
  <div class="section-label fade-in">O F F I C I A L &nbsp; P H O T O S</div>
  <h2 class="section-title fade-in">灵 山 实 景</h2>
  <div class="section-line fade-in"></div>
  <div class="carousel-shell fade-in" id="officialCarousel">
    <div class="carousel-track">
      <div class="carousel-slide"><img src="https://nwzimg.wezhan.cn/contents/sitefiles2069/10345210/images/52555881.jpg" alt="灵山官方宣传图"><div class="carousel-caption"><strong>云岭灵山</strong><span>官网首页实景宣传图</span></div></div>
      <div class="carousel-slide"><img src="https://nwzimg.wezhan.cn/contents/sitefiles2069/10345210/images/52269999.jpg" alt="灵山山水景观"><div class="carousel-caption"><strong>山水画境</strong><span>景区真实宣传照片</span></div></div>
      <div class="carousel-slide"><img src="https://nwzimg.wezhan.cn/contents/sitefiles2069/10345210/images/52552188.jpg" alt="灵山自然风光"><div class="carousel-caption"><strong>峰林胜境</strong><span>景区真实宣传照片</span></div></div>
      <div class="carousel-slide"><img src="https://nwzimg.wezhan.cn/contents/sitefiles2069/10345210/images/52269997.jpg" alt="灵山云海风光"><div class="carousel-caption"><strong>云海晴岚</strong><span>景区真实宣传照片</span></div></div>
      <div class="carousel-slide"><img src="https://nwzimg.wezhan.cn/contents/sitefiles2069/10345210/images/52555880.jpg" alt="灵山旅游风光"><div class="carousel-caption"><strong>文旅灵山</strong><span>景区真实宣传照片</span></div></div>
    </div>
    <div class="carousel-dots" aria-label="轮播切换"></div>
  </div>
</section>

<section class="section spots">
  <div class="section-label fade-in">H I G H L I G H T S</div>
  <h2 class="section-title fade-in">景 区 亮 点</h2>
  <div class="section-line fade-in"></div>
  <div class="spot-grid">
    <div class="spot-card fade-in">
      <img src="https://nwzimg.wezhan.cn/contents/sitefiles2072/10360143/images/52555876.jpg"
           alt="灵山大佛" loading="lazy"
           onerror="this.src='data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 width=%22600%22 height=%22450%22><rect fill=%22%238B0000%22 width=%22600%22 height=%22450%22/><text fill=%22%23C9A96E%22 x=%22300%22 y=%22230%22 text-anchor=%22middle%22 font-size=%2240%22 font-family=%22serif%22>灵 山 大 佛</text></svg>'">
      <div class="spot-overlay"></div>
      <div class="spot-info">
        <h3>灵山大佛</h3>
        <p>世界最高露天青铜释迦牟尼立像 · 通高88米 · 总用铜量725吨</p>
      </div>
    </div>
    <div class="spot-card fade-in">
      <img src="https://nwzimg.wezhan.cn/contents/sitefiles2072/10360143/images/52555875.jpg"
           alt="灵山梵宫" loading="lazy"
           onerror="this.src='data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 width=%22600%22 height=%22450%22><rect fill=%22%238B0000%22 width=%22600%22 height=%22450%22/><text fill=%22%23C9A96E%22 x=%22300%22 y=%22230%22 text-anchor=%22middle%22 font-size=%2240%22 font-family=%22serif%22>灵 山 梵 宫</text></svg>'">
      <div class="spot-overlay"></div>
      <div class="spot-info">
        <h3>灵山梵宫</h3>
        <p>建筑面积7.2万㎡ · 佛教艺术的卢浮宫 · 穹顶天象图</p>
      </div>
    </div>
    <div class="spot-card fade-in">
      <img src="https://nwzimg.wezhan.cn/contents/sitefiles2072/10360143/images/52555873.jpg"
           alt="九龙灌浴" loading="lazy"
           onerror="this.src='data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 width=%22600%22 height=%22450%22><rect fill=%22%238B0000%22 width=%22600%22 height=%22450%22/><text fill=%22%23C9A96E%22 x=%22300%22 y=%22230%22 text-anchor=%22middle%22 font-size=%2240%22 font-family=%22serif%22>九 龙 灌 浴</text></svg>'">
      <div class="spot-overlay"></div>
      <div class="spot-info">
        <h3>九龙灌浴</h3>
        <p>总高27.5米 · 每日4-5场 · 再现释迦牟尼诞生九龙吐水奇观</p>
      </div>
    </div>
    <div class="spot-card fade-in">
      <img src="https://nwzimg.wezhan.cn/contents/sitefiles2072/10360143/images/52555870.jpg"
           alt="五印坛城" loading="lazy"
           onerror="this.src='data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 width=%22600%22 height=%22450%22><rect fill=%22%238B0000%22 width=%22600%22 height=%22450%22/><text fill=%22%23C9A96E%22 x=%22300%22 y=%22230%22 text-anchor=%22middle%22 font-size=%2240%22 font-family=%22serif%22>五 印 坛 城</text></svg>'">
      <div class="spot-overlay"></div>
      <div class="spot-info">
        <h3>五印坛城</h3>
        <p>藏传佛教风格建筑 · 金顶红墙 · 转经廊转经筒</p>
      </div>
    </div>
    <div class="spot-card fade-in">
      <img src="https://nwzimg.wezhan.cn/contents/sitefiles2072/10360143/images/59989862.jpeg"
           alt="祥符禅寺" loading="lazy"
           onerror="this.src='data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 width=%22600%22 height=%22450%22><rect fill=%22%238B0000%22 width=%22600%22 height=%22450%22/><text fill=%22%23C9A96E%22 x=%22300%22 y=%22230%22 text-anchor=%22middle%22 font-size=%2240%22 font-family=%22serif%22>祥 符 禅 寺</text></svg>'">
      <div class="spot-overlay"></div>
      <div class="spot-info">
        <h3>祥符禅寺</h3>
        <p>江南名刹 · 千年银杏 · 六角古井 · 江南第一钟重12.8吨</p>
      </div>
    </div>
    <div class="spot-card fade-in">
      <img src="https://nwzimg.wezhan.cn/contents/sitefiles2072/10360143/images/59989839.jpeg"
           alt="曼飞龙塔" loading="lazy"
           onerror="this.src='data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 width=%22600%22 height=%22450%22><rect fill=%22%238B0000%22 width=%22600%22 height=%22450%22/><text fill=%22%23C9A96E%22 x=%22300%22 y=%22230%22 text-anchor=%22middle%22 font-size=%2240%22 font-family=%22serif%22>曼 飞 龙 塔</text></svg>'">
      <div class="spot-overlay"></div>
      <div class="spot-info">
        <h3>曼飞龙塔</h3>
        <p>南传佛教风格建筑 · 园林景观 · 禅意空间</p>
      </div>
    </div>
  </div>
</section>

<!-- 数字统计 -->
<section class="section stats-section fade-in">
  <div style="display:flex;justify-content:center;gap:60px;flex-wrap:wrap">
    <div class="fade-in">
      <div class="stat-num">88<span>m</span></div>
      <div class="stat-label">灵山大佛高度</div>
    </div>
    <div class="fade-in">
      <div class="stat-num">1300<span>年</span></div>
      <div class="stat-label">唐代至今历史</div>
    </div>
    <div class="fade-in">
      <div class="stat-num">30<span>万㎡</span></div>
      <div class="stat-label">景区占地面积</div>
    </div>
    <div class="fade-in">
      <div class="stat-num">5A</div>
      <div class="stat-label">国家旅游景区</div>
    </div>
  </div>
</section>

<!-- 公告快讯 -->
{% if announcements_list %}
<section class="section" style="background:var(--warm-light)">
  <div class="section-label fade-in">N E W S</div>
  <h2 class="section-title fade-in">景 区 公 告</h2>
  <div class="section-line fade-in"></div>
  <div style="max-width:800px;margin:0 auto;display:flex;flex-direction:column;gap:12px">
    {% for a in announcements_list[:3] %}
    <div class="fade-in" style="background:#fff;border-radius:10px;padding:16px 20px;box-shadow:0 1px 4px rgba(139,0,0,0.05);border-left:3px solid #C9A96E">
      <span style="display:inline-block;padding:2px 10px;border-radius:10px;font-size:11px;font-weight:bold;margin-right:8px;{% if a.get('type')=='event' %}background:#FFF5F5;color:#C41A1A{% elif a.get('type')=='discount' %}background:#E8F5E9;color:#2E7D32{% else %}background:#FFF8E1;color:#8B6914{% endif %}">{{a.get('type','通知')}}</span>
      <strong style="color:var(--text-primary)">{{a.get('title','')}}</strong>
      <span style="float:right;font-size:11px;color:var(--text-muted)">{{a.get('time','')[:10]}}</span>
    </div>
    {% endfor %}
  </div>
</section>
{% endif %}

<!-- CTA入口 -->
<section class="section" style="background:#fff;text-align:center">
  <div class="section-label fade-in">B E G I N &nbsp; Y O U R &nbsp; J O U R N E Y</div>
  <h2 class="section-title fade-in">开 始 你 的 灵 山 之 旅</h2>
  <div class="section-line fade-in"></div>
  <p class="fade-in" style="color:var(--text-muted);letter-spacing:1px;line-height:2">
    {% if login_user %}
    欢迎回来，<strong style="color:var(--red-primary)">{{login_user}}</strong>
    {% else %}
    登录后即可体验 AI 智慧导览 · 客流预测 · 景区服务
    {% endif %}
  </p>
  <div class="fade-in" style="display:flex;gap:16px;justify-content:center;flex-wrap:wrap;margin-top:24px">
    <a href="/guide" class="btn btn-primary">AI 智慧导览</a>
    <a href="/smart-plan" class="btn btn-outline">智游规划</a>
    <a href="/predict" class="btn btn-outline">客流预测</a>
    <a href="/my" class="btn btn-gold">{% if login_user %}个人中心{% else %}登录 / 注册{% endif %}</a>
  </div>
</section>

<!-- 页脚 -->
{{footer|safe}}

<script>
// 淡入动画
const observer = new IntersectionObserver((entries) => {
  entries.forEach(entry => {
    if (entry.isIntersecting) {
      entry.target.classList.add('visible');
    }
  });
}, { threshold: 0.15 });
document.querySelectorAll('.fade-in').forEach(el => observer.observe(el));

// Hero 文字立即显示
document.getElementById('heroText').classList.add('visible');

// 官网实景轮播
(function(){
  const carousel = document.getElementById('officialCarousel');
  if(!carousel) return;
  const track = carousel.querySelector('.carousel-track');
  const slides = carousel.querySelectorAll('.carousel-slide');
  const dotsWrap = carousel.querySelector('.carousel-dots');
  let index = 0;
  slides.forEach((_, i) => {
    const dot = document.createElement('button');
    dot.className = 'carousel-dot' + (i === 0 ? ' active' : '');
    dot.type = 'button';
    dot.setAttribute('aria-label', '切换到第' + (i + 1) + '张');
    dot.onclick = () => go(i);
    dotsWrap.appendChild(dot);
  });
  const dots = dotsWrap.querySelectorAll('.carousel-dot');
  function go(next){
    index = next % slides.length;
    if(index < 0) index = slides.length - 1;
    track.style.transform = 'translateX(-' + (index * 100) + '%)';
    dots.forEach((dot, i) => dot.classList.toggle('active', i === index));
  }
  const prev = document.createElement('button');
  const next = document.createElement('button');
  prev.className = 'slide-arrow prev'; next.className = 'slide-arrow next';
  prev.type = next.type = 'button';
  prev.innerHTML = '&lsaquo;'; next.innerHTML = '&rsaquo;';
  prev.onclick = () => go(index - 1); next.onclick = () => go(index + 1);
  carousel.appendChild(prev); carousel.appendChild(next);
  let wheelLock = false;
  carousel.addEventListener('wheel', function(e){
    const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
    if(Math.abs(delta) < 8) return;
    e.preventDefault();
    if(wheelLock) return;
    wheelLock = true;
    go(index + (delta > 0 ? 1 : -1));
    setTimeout(() => wheelLock = false, 520);
  }, {passive:false});
  setInterval(() => go(index + 1), 4200);
})();

// 首页首屏实景轮播
(function(){
  const hero = document.getElementById('heroCarousel');
  if(!hero) return;
  const slides = hero.querySelectorAll('.hero-slide');
  const dotsWrap = document.querySelector('.hero-dots');
  if(!slides.length || !dotsWrap) return;
  let index = 0;
  slides.forEach((_, i) => {
    const dot = document.createElement('button');
    dot.className = 'hero-dot' + (i === 0 ? ' active' : '');
    dot.type = 'button';
    dot.setAttribute('aria-label', '首页轮播第' + (i + 1) + '张');
    dot.onclick = () => go(i);
    dotsWrap.appendChild(dot);
  });
  const dots = dotsWrap.querySelectorAll('.hero-dot');
  function go(next){
    index = next % slides.length;
    if(index < 0) index = slides.length - 1;
    slides.forEach((slide, i) => slide.classList.toggle('active', i === index));
    dots.forEach((dot, i) => dot.classList.toggle('active', i === index));
  }
  const prev = document.createElement('button');
  const next = document.createElement('button');
  prev.className = 'slide-arrow prev'; next.className = 'slide-arrow next';
  prev.type = next.type = 'button';
  prev.innerHTML = '&lsaquo;'; next.innerHTML = '&rsaquo;';
  prev.onclick = () => go(index - 1); next.onclick = () => go(index + 1);
  hero.appendChild(prev); hero.appendChild(next);
  let wheelLock = false;
  hero.addEventListener('wheel', function(e){
    const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
    if(Math.abs(delta) < 8) return;
    e.preventDefault();
    if(wheelLock) return;
    wheelLock = true;
    go(index + (delta > 0 ? 1 : -1));
    setTimeout(() => wheelLock = false, 520);
  }, {passive:false});
  setInterval(() => go(index + 1), 4800);
})();
</script>
</body>
</html>''', login_user=login_user, design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), announcements_list=announcements_list)


# ====================== AI导游页面 ======================
@app.route('/guide')
def ai_guide():
    dh_config = get_tencent_dh_config()
    char_key = avatar_config.get('current_character', 'male_guide')
    character = avatar_config.get('characters', {}).get(char_key, DEFAULT_AVATAR['characters']['male_guide'])
    greeting = dh_config.get('greeting') or avatar_config.get('greeting', '欢迎来到灵山胜境，我是您的 AI 导游「小灵」。')
    import json as json_mod
    char_config_json = json_mod.dumps(character, ensure_ascii=False)
    all_chars = avatar_config.get('characters', DEFAULT_AVATAR['characters'])
    all_chars_json = json_mod.dumps(all_chars, ensure_ascii=False)
    current_char_key = char_key
    return render_template_string('''
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>灵山胜境 AI 智慧导览</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}
body{background:var(--warm-white);height:100vh;overflow:hidden;color:var(--text-primary);padding-top:0!important}
.guide-shell{height:calc(100vh - 76px);max-width:1280px;margin:76px auto 0;padding:16px 24px 20px;display:grid;grid-template-columns:340px minmax(0,1fr);gap:20px}
.human-panel,.chat-panel{background:#fff;border:1px solid var(--warm-border);border-radius:10px;box-shadow:0 4px 18px rgba(44,28,10,0.06);overflow:hidden}
.human-panel{display:flex;flex-direction:column;min-height:0}
.human-head{height:54px;padding:0 16px;background:var(--nav-layer);border-bottom:1px solid var(--warm-border);display:flex;align-items:center;justify-content:space-between}
.human-title{font-size:14px;letter-spacing:2px;color:var(--red-deep)}
.status-dot{width:8px;height:8px;border-radius:50%;background:#5ca66a;display:inline-block;margin-right:8px}
.status-dot.speaking{background:var(--gold-primary);box-shadow:0 0 8px rgba(201,169,110,.7)}
.mute-btn{width:32px;height:32px;border-radius:50%;border:1px solid var(--warm-border);background:#fff;cursor:pointer}
.dh-stage{position:relative;flex:1;min-height:420px;background:#d4d9e1}
.dh-stage iframe{position:absolute;inset:0;width:100%;height:100%;border:0}
.dh-hint{position:absolute;left:14px;right:14px;bottom:14px;z-index:2;padding:10px 12px;border:1px solid rgba(201,169,110,.34);border-radius:8px;background:rgba(255,255,255,.88);color:#6f5430;font-size:12px;line-height:1.7;box-shadow:0 6px 18px rgba(44,28,10,.08);pointer-events:none}
.dh-hint.is-hidden{display:none}
.chat-panel{display:flex;flex-direction:column;padding:16px;min-width:0}
.quick-bar{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px}
.quick-btn{padding:8px 14px;border-radius:999px;border:1px solid var(--warm-border);background:var(--warm-light);font-size:12px;cursor:pointer}
.quick-btn:hover{border-color:var(--gold-primary);color:var(--red-primary)}
.msg-container{flex:1;overflow:auto;padding:8px 4px}
.msg{max-width:78%;padding:12px 16px;margin:8px 0;border-radius:14px;font-size:14px;line-height:1.8}
.msg.user{margin-left:auto;background:var(--red-primary);color:#fff;border-bottom-right-radius:4px}
.msg.bot{margin-right:auto;background:var(--warm-light);border:1px solid var(--warm-border);border-bottom-left-radius:4px}
.input-row{display:flex;gap:8px;margin-top:10px}
.input-row input{flex:1;padding:12px 16px;border-radius:999px;border:1px solid var(--warm-border);outline:none}
.input-row button{padding:12px 20px;border:0;border-radius:999px;background:var(--red-primary);color:#fff;cursor:pointer}
.input-row button.secondary{background:var(--gold-primary)}
@media(max-width:820px){body{overflow:auto}.guide-shell{height:auto;margin-top:68px;padding:12px;grid-template-columns:1fr}.dh-stage{height:360px;min-height:360px}.chat-panel{min-height:560px}}
</style>
</head>
<body>
{{nav|safe}}
<main class="guide-shell">
  <section class="human-panel">
    <div class="human-head">
      <div class="human-title"><span class="status-dot" id="statusDot"></span>灵山导游「小灵」<span style="font-size:11px;color:#888;margin-left:6px">腾讯云数字人</span></div>
      <button class="mute-btn" id="muteBtn" onclick="toggleMute()" title="声音开关">🔊</button>
    </div>
    <div class="dh-stage">
      <iframe id="tencentDhFrame" src="{{tencent_dh_url}}" allow="microphone; autoplay; camera; fullscreen" referrerpolicy="no-referrer-when-downgrade"></iframe>
      <div class="dh-hint" id="dhHint">点击数字人区域的“开始服务”后，小灵会同步播报回答。</div>
    </div>
  </section>
  <section class="chat-panel">
    <div class="quick-bar">
      <button class="quick-btn" onclick="fillQ('灵山大佛有多高？')">灵山大佛</button>
      <button class="quick-btn" onclick="fillQ('推荐一条灵山一日游路线')">一日游</button>
      <button class="quick-btn" onclick="fillQ('灵山胜境门票多少钱？')">门票价格</button>
      <button class="quick-btn" onclick="fillQ('九龙灌浴表演是什么？')">九龙灌浴</button>
      <button class="quick-btn" onclick="fillQ('介绍一下灵山梵宫')">灵山梵宫</button>
      <button class="quick-btn" onclick="fillQ('灵山有什么好吃的？')">美食推荐</button>
    </div>
    <div class="msg-container" id="msgCon"><div class="msg bot">{{greeting|safe}}</div></div>
    <div class="input-row">
      <input id="qInput" placeholder="输入您的问题...">
      <button onclick="sendChat()">发送</button>
      <button class="secondary" onclick="toggleVoice()">语音</button>
    </div>
  </section>
</main>
<script>
const tencentDhFrame=document.getElementById('tencentDhFrame');
const statusDot=document.getElementById('statusDot');
const muteBtn=document.getElementById('muteBtn');
const dhHint=document.getElementById('dhHint');
const msgCon=document.getElementById('msgCon');
const qInput=document.getElementById('qInput');
const TENCENT_DH_VOLUME={{tencent_dh_volume|tojson}};
let isMuted=false;
let recognition=null;
let sessionId=localStorage.getItem('session_id')||Date.now().toString();
localStorage.setItem('session_id',sessionId);
function escapeHtml(s){return String(s).replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));}
function postTencentDigitalHuman(type,payload){if(!tencentDhFrame||!tencentDhFrame.contentWindow)return false;tencentDhFrame.contentWindow.postMessage(Object.assign({type:type},payload||{}),'*');return true;}
function setDigitalHumanSpeaking(v){statusDot.classList.toggle('speaking',!!v);}
function speakDigitalHuman(text){if(!text||isMuted)return;setDigitalHumanSpeaking(true);postTencentDigitalHuman('tencent-dh-speak',{text:text,volume:TENCENT_DH_VOLUME});setTimeout(()=>setDigitalHumanSpeaking(false),Math.min(18000,Math.max(2500,text.length*220)));}
function toggleMute(){isMuted=!isMuted;muteBtn.textContent=isMuted?'🔇':'🔊';if(isMuted)postTencentDigitalHuman('tencent-dh-stop');}
function fillQ(text){qInput.value=text;sendChat();}
async function requestChatStream(message,onText){
  const res=await fetch('/chat-stream-api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({query:message,session_id:sessionId})});
  if(!res.ok||!res.body)throw new Error('stream unavailable');
  const reader=res.body.getReader();
  const decoder=new TextDecoder();
  let buffer='',answer='',oralText='';
  while(true){
    const chunk=await reader.read();
    if(chunk.done)break;
    buffer+=decoder.decode(chunk.value,{stream:true});
    const lines=buffer.split('\\n');
    buffer=lines.pop();
    for(const line of lines){
      if(!line.trim())continue;
      const data=JSON.parse(line);
      if(data.delta){answer+=data.delta;onText(answer);}
      if(data.done){answer=data.answer||answer;oralText=data.oral_text||answer;onText(answer);}
    }
  }
  return {answer:answer,oral_text:oralText||answer};
}
async function requestChat(message,onText){
  try{return await requestChatStream(message,onText);}
  catch(e){
    const res=await fetch('/chat-api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({query:message,session_id:sessionId})});
    const data=await res.json();
    const answer=data.answer||data.reply||'抱歉，小灵暂时没有找到答案。';
    onText(answer);
    return {answer:answer,oral_text:data.oral_text||answer};
  }
}
function showThinking(){const id='thinking_'+Date.now();msgCon.innerHTML+=`<div class="msg bot" id="${id}">小灵正在思考...</div>`;msgCon.scrollTop=msgCon.scrollHeight;return id;}
async function sendChat(){
  const q=qInput.value.trim(); if(!q)return;
  msgCon.innerHTML+=`<div class="msg user">${escapeHtml(q)}</div>`; qInput.value='';
  const thinkingId=showThinking();
  const botMsg=document.createElement('div');
  botMsg.className='msg bot';
  let botInserted=false;
  const updateBot=(text)=>{
    document.getElementById(thinkingId)?.remove();
    if(!botInserted){msgCon.appendChild(botMsg);botInserted=true;}
    botMsg.textContent=text;
    msgCon.scrollTop=msgCon.scrollHeight;
  };
  try{
    const data=await requestChat(q,updateBot);
    speakDigitalHuman(data.oral_text||data.answer);
  }catch(e){
    document.getElementById(thinkingId)?.remove();
    msgCon.innerHTML+=`<div class="msg bot">网络异常，请稍后再试。</div>`;
  }
}
function toggleVoice(){
  const SpeechRecognition=window.SpeechRecognition||window.webkitSpeechRecognition;
  if(!SpeechRecognition){alert('当前浏览器不支持语音识别');return;}
  if(recognition){recognition.stop();recognition=null;return;}
  recognition=new SpeechRecognition();recognition.lang='zh-CN';recognition.interimResults=false;recognition.continuous=false;
  recognition.onresult=e=>{qInput.value=e.results[0][0].transcript;sendChat();recognition=null;};
  recognition.onend=()=>{recognition=null;};
  recognition.start();
}
qInput.addEventListener('keydown',e=>{if(e.key==='Enter')sendChat();});
window.addEventListener('message',e=>{const msg=e.data||{};if(msg.type==='tencent-dh-status'){console.log('[TencentDH]',msg.status,msg.detail||'');if(['ready','volume-set','play-requested'].includes(msg.status)&&dhHint)dhHint.classList.add('is-hidden');}});
</script>
</body>
</html>
''', design_css=get_design_system_css(), nav=get_nav_bar(), greeting=greeting.replace('\n', '<br>'), tencent_dh_url=build_tencent_dh_bridge_url(dh_config), tencent_dh_volume=str(dh_config.get("volume", "1")))
    return render_template_string('''
<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, user-scalable=no">
    <title>灵山胜境 AI智慧导游</title>
    <!-- 腾讯云数字人由同源 iframe 桥接页加载；不再加载本地 Live2D 依赖 -->
    ''' + GOOGLE_FONTS_HEAD + '''
    <style>
    {{design_css|safe}}
    :root {
        --gold: #C9A96E; --gold-light: #E8D5A3;
        --dark: #C41A1A; --dark-bg: #8B0000;
        --bg: #FDFAF6; --card-bg: #fff;
        --text: #2C2C2C; --muted: #A0A0A0;
        --border: #E8E0D5; --light-bg: #F5F0E8;
    }
    body{
        font-family:"Noto Serif SC","STSong","Songti SC","Microsoft YaHei",sans-serif;
        background:var(--bg); padding:0; height:100vh;
        display:flex; flex-direction:column; overflow:hidden;
        color:var(--text);
    }
    .wrap{
        flex:1; display:flex; gap:24px; max-width:1260px; width:100%;
        margin:0 auto; padding:20px 24px; overflow:hidden; min-height:0;
    }

    /* ===== 数字人卡片 ===== */
    .human-box{
        width:310px; min-width:270px; border-radius:12px; overflow:hidden;
        background:var(--card-bg);
        box-shadow:0 4px 20px rgba(0,0,0,0.06);
        flex-shrink:0; display:flex; flex-direction:column;
        border:1px solid var(--border);
    }
    .human-name{
        display:flex; justify-content:space-between; align-items:center;
        padding:12px 16px; background:rgba(212,168,83,0.08);
        color:#3a3a3a; font-size:13px; letter-spacing:1.5px;
        flex-shrink:0; border-bottom:1px solid var(--border);
    }
    .human-name .name-left{display:flex; align-items:center; gap:8px;}
    .human-name .title{font-weight:500;}
    .human-name .subtitle{font-size:10px; opacity:0.55; font-weight:400; display:block; margin-top:1px; letter-spacing:1px;}
    .dh-wrap{
        flex:1; min-height:200px; position:relative; overflow:hidden;
        background:linear-gradient(180deg, #fdfaf5 0%, #f0ebe0 100%);
    }
    .dh-wrap canvas{display:block;}
    .tencent-dh-frame{
        display:block;width:100%;height:100%;border:0;background:#d4d9e1;
        position:absolute;inset:0;z-index:4;
    }
    .dh-wrap .dh-info{color:rgba(0,0,0,0.45); text-align:center; z-index:2; padding:20px;}
    .dh-wrap .dh-info .icon{font-size:56px; display:block; margin-bottom:10px;}
    .dh-wrap .spinner{width:28px;height:28px;border:2px solid rgba(0,0,0,0.08);border-top-color:var(--gold);border-radius:50%;animation:spin 1s linear infinite;margin:0 auto 8px;}
    @keyframes spin{to{transform:rotate(360deg)}}
    .status-dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#6b8;flex-shrink:0;}
    .status-dot.speaking{background:var(--gold);box-shadow:0 0 6px var(--gold);}

    /* 静音按钮 */
    .mute-btn{
        width:32px;height:32px;border-radius:50%;
        border:1px solid rgba(0,0,0,0.15);
        background:transparent;color:var(--text-muted);cursor:pointer;
        font-size:14px;display:flex;align-items:center;justify-content:center;
        transition:all 0.3s;flex-shrink:0;
    }
    .mute-btn:hover{background:rgba(0,0,0,0.04);border-color:#555;color:#555;}
    .mute-btn.muted{background:rgba(200,80,80,0.12);border-color:rgba(200,110,110,0.4);}

    .chat-box{
        flex:1;display:flex;flex-direction:column;gap:10px;
        min-width:320px;overflow:hidden;
        background:var(--card-bg);border-radius:12px;padding:16px 20px;
        box-shadow:0 2px 20px rgba(0,0,0,0.04);
        border:1px solid var(--border);
    }
    .quick-bar{display:flex;gap:8px;flex-wrap:wrap;flex-shrink:0;}
    .quick-btn{
        padding:7px 16px;background:var(--light-bg);color:#555;
        border:1px solid var(--border);border-radius:20px;
        cursor:pointer;transition:all 0.25s;font-size:12px;
        letter-spacing:0.5px;font-family:inherit;white-space:nowrap;
    }
    .quick-btn:hover{background:var(--gold);color:#fff;border-color:var(--gold);transform:translateY(-1px);}

    .msg-container{
        flex:1;overflow-y:auto;padding:8px 4px;min-height:0;
        scroll-behavior:smooth;
    }
    .msg-container::-webkit-scrollbar{width:4px;}
    .msg-container::-webkit-scrollbar-thumb{background:#ddd;border-radius:4px;}

    .msg{
        padding:12px 18px;border-radius:14px;margin:8px 0;max-width:78%;
        line-height:1.7;word-break:break-word;font-size:13px;
    }
    .user{
        background:var(--dark);color:#fff;margin-left:auto;
        border-bottom-right-radius:4px;
    }
    .bot{
        background:var(--light-bg);color:var(--text);margin-right:auto;
        border-bottom-left-radius:4px;border:1px solid var(--border);
    }

    /* 偏好选择 */
    .personalization-bar{
        background:var(--light-bg);border-radius:12px;
        padding:10px 14px;border:1px solid var(--border);flex-shrink:0;
    }
    .personalization-title{
        font-size:11px;color:var(--muted);margin-bottom:8px;
        text-align:center;letter-spacing:1px;
    }
    .personalization-options{display:flex;flex-wrap:wrap;gap:6px;justify-content:center;}
    .pref-item{
        background:#fff;border-radius:20px;padding:6px 13px;
        cursor:pointer;transition:all 0.25s;display:flex;align-items:center;
        gap:5px;border:1px solid var(--border);font-size:12px;
    }
    .pref-item:hover{transform:translateY(-1px);border-color:var(--gold);box-shadow:0 3px 12px rgba(212,168,83,0.15);}
    .pref-icon{font-size:15px;}
    .pref-name{font-weight:500;color:#555;}
    .pref-desc{font-size:10px;color:var(--muted);display:none;}
    @media(min-width:768px){.pref-desc{display:inline;margin-left:3px;}}

    /* 输入行 */
    .input-row{display:flex;gap:8px;flex-shrink:0;}
    .input-row input{
        flex:1;padding:12px 18px;border-radius:24px;
        border:1px solid var(--border);outline:none;font-size:13px;
        background:var(--light-bg);font-family:inherit;
        transition:border-color 0.3s;
    }
    .input-row input:focus{border-color:var(--gold);box-shadow:0 0 0 3px rgba(212,168,83,0.08);}
    .input-row button{
        padding:12px 22px;background:var(--dark);color:#fff;
        border:none;border-radius:24px;cursor:pointer;
        font-size:13px;letter-spacing:1px;font-family:inherit;
        transition:all 0.3s;white-space:nowrap;
    }
    .input-row button:hover{background:var(--gold);transform:translateY(-1px);}
    .voice-btn{background:var(--gold)!important;}
    .voice-btn:hover{background:#c4963f!important;}

    @media(max-width:768px){
        body{overflow-y:auto;}
        .wrap{flex-direction:column;height:auto;padding:12px;gap:14px;}
        .human-box{width:100%;flex-shrink:0;}
        .dh-wrap{height:280px;flex:none;}
        .chat-box{flex:none;height:auto;}
        .msg-container{max-height:350px;}
        .msg{max-width:92%;}
    }
    </style>
</head>
<body>
    {{nav|safe}}
    <div class="wrap">
        <div class="human-box" id="humanBox">
            <div class="human-name">
                <div class="name-left">
                    <span class="status-dot" id="statusDot"></span>
                    <span>🏔️ 灵山导游「小灵」<span class="subtitle">AI数字人</span></span>
                </div>
                <button class="mute-btn" id="muteBtn" onclick="toggleMute()" title="声音开关">🔊</button>
            </div>
            <!-- 数字人渲染区 -->
            <div class="dh-wrap" id="dhWrap">
                <iframe id="tencentDhFrame" class="tencent-dh-frame" src="{{ tencent_dh_url }}" allow="microphone; autoplay; camera; fullscreen" referrerpolicy="no-referrer-when-downgrade"></iframe>
                <canvas id="live2dCanvas" style="width:100%;height:100%;display:none;"></canvas>
                <div class="dh-info" id="dhInfo" style="display:none;">
                    <span class="icon">🤖</span>
                    <div id="dhInfoText">AI语音导游已就绪<br>提问即可获得语音回答</div>
                </div>
                <div class="spinner" id="dhSpinner" style="display:none;"></div>
            </div>
        </div>
        <div class="chat-box">
            <div class="quick-bar">
                <button class="quick-btn" onclick="fillQ('灵山大佛有多高')">🏛️ 灵山大佛</button>
                <button class="quick-btn" onclick="fillQ('一日游路线推荐')">🗺️ 一日游</button>
                <button class="quick-btn" onclick="fillQ('门票多少钱')">🎫 门票价格</button>
                <button class="quick-btn" onclick="fillQ('九龙灌浴表演')">🌊 九龙灌浴</button>
                <button class="quick-btn" onclick="fillQ('灵山梵宫')">🕍 灵山梵宫</button>
                <button class="quick-btn" onclick="fillQ('有什么好吃的')">🍜 美食推荐</button>
            </div>
            <div class="msg-container" id="msgCon">
                <div class="msg bot">{{greeting|safe}}</div>
            </div>

            <!-- 个性化推荐区域 -->
            <div class="personalization-bar">
                <div class="personalization-title">✨ 选择您的偏好，小灵为您定制专属攻略</div>
                <div class="personalization-options">
                    <div class="pref-item" data-pref="历史爱好者"><span class="pref-icon">🏛️</span><span class="pref-name">历史爱好者</span><span class="pref-desc">历史文化深度游</span></div>
                    <div class="pref-item" data-pref="自然风光爱好者"><span class="pref-icon">🌿</span><span class="pref-name">自然风光</span><span class="pref-desc">山水美景</span></div>
                    <div class="pref-item" data-pref="亲子家庭"><span class="pref-icon">👨‍👩‍👧</span><span class="pref-name">亲子家庭</span><span class="pref-desc">带娃路线</span></div>
                    <div class="pref-item" data-pref="摄影爱好者"><span class="pref-icon">📸</span><span class="pref-name">摄影爱好者</span><span class="pref-desc">拍照打卡</span></div>
                    <div class="pref-item" data-pref="美食探寻者"><span class="pref-icon">🍜</span><span class="pref-name">美食探寻</span><span class="pref-desc">素斋美食</span></div>
                    <div class="pref-item" data-pref="祈福朝拜"><span class="pref-icon">🙏</span><span class="pref-name">祈福朝拜</span><span class="pref-desc">祈福许愿</span></div>
                </div>
            </div>

            <div class="input-row">
                <input id="qInput" placeholder="输入您的问题...">
                <button onclick="sendChat()">发送 ✨</button>
                <button id="voiceBtn" class="voice-btn" onclick="toggleVoice()">🎤 语音</button>
            </div>
        </div>
    </div>

    <script>
        // ==================== Live2D / Canvas 2D 数字人（增强版） ====================
        const TENCENT_DIGITAL_HUMAN_ENABLED = true;
        const TENCENT_DH_VOLUME = {{ tencent_dh_volume|tojson }};
        const allCharacters = JSON.parse('{{ all_chars_json|safe }}');

        const savedChar = localStorage.getItem('lingshan_char');
        let currentCharKey = (savedChar && allCharacters[savedChar]) ? savedChar : '{{ current_char_key|safe }}';
        let charConfig = allCharacters[currentCharKey];
        let C = charConfig.theme;

        // ==================== Canvas 2D 绘制代码 ====================

        // ===== 原有变量（稍后会被覆盖的 C 重新读取） =====
        const statusDot = document.getElementById('statusDot');
        const dhInfo = document.getElementById('dhInfo');
        const dhInfoText = document.getElementById('dhInfoText');
        const dhSpinner = document.getElementById('dhSpinner');
        const tencentDhFrame = document.getElementById('tencentDhFrame');
        const live2dCanvas = document.getElementById('live2dCanvas');
        const ctx = live2dCanvas.getContext('2d');

        let animMode = 'init';
        let animFrameId = null;
        let mouthOpen = 0;
        let time = 0;
        let blinkState = 1;
        let nextBlinkIn = 120;
        let particles = [];
        // Live2D 动作状态（精简：只用眨眼+呼吸。手势由导游手势系统驱动）
        let breathPhase = 0, doubleBlinkTimer = 0;
        // 导游手势系统
        let gestureIndex = -1, gestureTimer = 0, gestureProgress = 1;
        let fromGesture = null, toGesture = null, returnToNeutral = false;
        // 预定义导游手势（ArmLA, ArmRA, ArmLB, ArmRB, BodyAngleX, BodyAngleY, HeadAngleX, HeadAngleY）
        // 手势仅控制头部/身体微动（手臂已硬编码内收，不再通过手势驱动）
        const GUIDE_GESTURES = [
            {bodyX:0, bodyY:0, headX:0.02, headY:0.01, dur:100},
            {bodyX:0.01, bodyY:0, headX:-0.02, headY:-0.01, dur:90},
            {bodyX:-0.01, bodyY:0, headX:0.01, headY:-0.01, dur:90},
            {bodyX:0, bodyY:0, headX:0.02, headY:0, dur:80},
            {bodyX:-0.01, bodyY:0, headX:-0.02, headY:-0.01, dur:70},
            {bodyX:0, bodyY:0, headX:0, headY:0.02, dur:100},
            {bodyX:-0.01, bodyY:0, headX:0.01, headY:-0.02, dur:85},
            {bodyX:0, bodyY:0, headX:0.03, headY:0, dur:80},
        ];
        const NEUTRAL = {bodyX:0, bodyY:0, headX:0, headY:0};
        // 上一帧实际值（用于手势过渡的起点）
        let lastBodyX = 0, lastBodyY = 0, lastHeadX = 0, lastHeadY = 0;

        /** ============ 粒子系统 ============ */
        function spawnParticle(w, h) {
            return {
                x: Math.random() * w,
                y: h + 10,
                vx: (Math.random() - 0.5) * 0.4,
                vy: -0.3 - Math.random() * 0.7,
                size: 0.8 + Math.random() * 2.5,
                alpha: 0.15 + Math.random() * 0.4,
                life: 1,
                decay: 0.002 + Math.random() * 0.006,
                hue: 30 + Math.random() * 30
            };
        }

        function updateParticles(w, h) {
            if (particles.length < 35 && Math.random() < 0.4) {
                particles.push(spawnParticle(w, h));
            }
            for (let i = particles.length - 1; i >= 0; i--) {
                const p = particles[i];
                p.x += p.vx;
                p.y += p.vy;
                p.life -= p.decay;
                if (p.life <= 0 || p.y < -20) particles.splice(i, 1);
            }
        }

        function drawParticles() {
            for (const p of particles) {
                ctx.beginPath();
                ctx.arc(p.x, p.y, p.size, 0, Math.PI * 2);
                ctx.fillStyle = `hsla(${p.hue}, 80%, 65%, ${p.alpha * p.life})`;
                ctx.fill();
            }
        }

        /** ============ Canvas 2D 动画角色（增强版） ============ */
        function resizeCanvas() {
            const wrap = live2dCanvas.parentElement;
            const w = wrap.clientWidth || 340;
            const h = wrap.clientHeight || 420;
            const dpr = Math.min(window.devicePixelRatio || 1, 2);
            live2dCanvas.width = w * dpr;
            live2dCanvas.height = h * dpr;
            live2dCanvas.style.width = w + 'px';
            live2dCanvas.style.height = h + 'px';
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        }

        function drawRoundRect(x, y, w, h, r) {
            ctx.beginPath();
            ctx.moveTo(x + r, y);
            ctx.lineTo(x + w - r, y);
            ctx.arcTo(x + w, y, x + w, y + r, r);
            ctx.lineTo(x + w, y + h - r);
            ctx.arcTo(x + w, y + h, x + w - r, y + h, r);
            ctx.lineTo(x + r, y + h);
            ctx.arcTo(x, y + h, x, y + h - r, r);
            ctx.lineTo(x, y + r);
            ctx.arcTo(x, y, x + r, y, r);
            ctx.closePath();
        }

        function drawCanvasCharacter() {
            if (animMode !== 'canvas2d') return;
            const w = live2dCanvas.width / (Math.min(window.devicePixelRatio || 1, 2));
            const h = live2dCanvas.height / (Math.min(window.devicePixelRatio || 1, 2));

            // 柔和的浮动动画
            const breathe = Math.sin(time * 0.012) * 2;
            const sway = Math.sin(time * 0.005) * 1;

            const cx = w / 2 + sway;
            const cy = h * 0.38 + breathe * 0.3;
            const headR = Math.min(w, h) * 0.34;  // 大头萌系比例

            ctx.clearRect(0, 0, w, h);

            // ===== 柔和渐变背景（浅色） =====
            const bgGrad = ctx.createRadialGradient(cx, cy - headR*0.5, headR*0.3, cx, cy + headR*1.5, Math.max(w, h)*0.8);
            bgGrad.addColorStop(0, '#fdfaf5');
            bgGrad.addColorStop(0.5, '#f5f0e8');
            bgGrad.addColorStop(1, '#e8e0d5');
            ctx.fillStyle = bgGrad;
            ctx.fillRect(0, 0, w, h);

            // ===== 可爱小粒子 =====
            updateParticles(w, h);
            drawParticles();

            // ===== 柔和光环 =====
            const glowAlpha = mouthOpen * 0.12;
            const glowR = headR * 1.3 + mouthOpen * 15;
            const glowGrad = ctx.createRadialGradient(cx, cy, headR * 0.5, cx, cy, glowR);
            glowGrad.addColorStop(0, `rgba(255,240,200,${0.03 + glowAlpha*0.6})`);
            glowGrad.addColorStop(0.7, `rgba(255,220,160,${0.02 + glowAlpha*0.3})`);
            glowGrad.addColorStop(1, 'rgba(255,200,100,0)');
            ctx.fillStyle = glowGrad;
            ctx.beginPath(); ctx.arc(cx, cy, glowR, 0, Math.PI*2); ctx.fill();

            // ===== 简化身体（圆润可爱） =====
            const bodyTop = cy + headR - 12;
            // 圆润梯形身体
            ctx.fillStyle = C.clothing;
            ctx.beginPath();
            ctx.moveTo(cx - headR*0.75, bodyTop + 10);
            ctx.quadraticCurveTo(cx - headR*0.9, cy + headR*1.5, cx - headR*0.5, h);
            ctx.lineTo(cx + headR*0.5, h);
            ctx.quadraticCurveTo(cx + headR*0.9, cy + headR*1.5, cx + headR*0.75, bodyTop + 10);
            ctx.closePath();
            ctx.fill();

            // 身体中间柔和高光
            const bodyHL = ctx.createLinearGradient(cx - headR*0.3, 0, cx + headR*0.3, 0);
            bodyHL.addColorStop(0, 'rgba(255,255,255,0)');
            bodyHL.addColorStop(0.5, 'rgba(255,255,255,0.08)');
            bodyHL.addColorStop(1, 'rgba(255,255,255,0)');
            ctx.fillStyle = bodyHL;
            ctx.beginPath();
            ctx.moveTo(cx - headR*0.3, bodyTop + 10);
            ctx.quadraticCurveTo(cx - headR*0.35, cy + headR*1.5, cx - headR*0.2, h);
            ctx.lineTo(cx + headR*0.2, h);
            ctx.quadraticCurveTo(cx + headR*0.35, cy + headR*1.5, cx + headR*0.3, bodyTop + 10);
            ctx.closePath();
            ctx.fill();

            // ===== 小圆领 =====
            ctx.fillStyle = C.collar;
            ctx.beginPath();
            ctx.ellipse(cx, cy + headR - 2, headR*0.5, headR*0.18, 0, 0, Math.PI*2);
            ctx.fill();
            ctx.strokeStyle = C.accent;
            ctx.lineWidth = 0.6;
            ctx.globalAlpha = 0.4;
            ctx.stroke();
            ctx.globalAlpha = 1;
            ctx.lineWidth = 1;

            // ===== 脖子小阴影 =====
            ctx.fillStyle = 'rgba(0,0,0,0.06)';
            ctx.beginPath();
            ctx.ellipse(cx, cy + headR - 8, headR*0.22, headR*0.08, 0, 0, Math.PI*2);
            ctx.fill();

            // ===== 大头圆脸（萌系比例） =====
            ctx.beginPath();
            ctx.arc(cx, cy, headR, 0, Math.PI*2);
            const faceGrad = ctx.createRadialGradient(cx - headR*0.15, cy - headR*0.2, headR*0.1, cx, cy, headR);
            faceGrad.addColorStop(0, C.skin);
            faceGrad.addColorStop(0.6, C.skin);
            faceGrad.addColorStop(0.9, C.skin_shadow);
            faceGrad.addColorStop(1, 'rgba(0,0,0,0.12)');
            ctx.fillStyle = faceGrad;
            ctx.fill();
            ctx.strokeStyle = 'rgba(0,0,0,0.08)';
            ctx.lineWidth = 0.5;
            ctx.stroke();
            ctx.lineWidth = 1;

            // ===== 头发（可爱风格） =====
            if (charConfig.hair_style !== 'none') {
                // 后发
                ctx.fillStyle = C.hair;
                ctx.beginPath();
                ctx.arc(cx, cy - headR*0.08, headR + 5, Math.PI*0.12, Math.PI*0.88);
                ctx.fill();

                if (charConfig.hair_style === 'long') {
                    [-1, 1].forEach(s => {
                        ctx.fillStyle = C.hair;
                        ctx.beginPath();
                        ctx.moveTo(cx + s*(headR - 4), cy);
                        ctx.quadraticCurveTo(cx + s*(headR + 10), cy + headR*0.25, cx + s*headR*0.72, cy + headR*1.1);
                        ctx.quadraticCurveTo(cx + s*headR*0.45, cy + headR*0.45, cx + s*headR*0.15, cy + headR*0.25);
                        ctx.fill();
                    });
                }

                // 刘海（可爱大刘海）
                ctx.fillStyle = C.hair;
                ctx.beginPath();
                ctx.arc(cx, cy - headR*0.3, headR + 2, Math.PI*0.82, Math.PI*1.18);
                ctx.fill();
                // 刘海碎发
                [-1, 1].forEach(s => {
                    ctx.beginPath();
                    ctx.moveTo(cx + s*headR*0.2, cy - headR*0.8);
                    ctx.quadraticCurveTo(cx + s*(headR+4), cy - headR*0.35, cx + s*(headR+2), cy - headR*0.1);
                    ctx.quadraticCurveTo(cx + s*headR*0.5, cy - headR*0.4, cx + s*headR*0.3, cy - headR*0.7);
                    ctx.fill();
                });

                // 发髻（小丸子头）
                ctx.fillStyle = C.hair;
                ctx.beginPath();
                ctx.arc(cx, cy - headR - 16, headR*0.35, 0, Math.PI*2);
                ctx.fill();
                // 丸子高光
                ctx.fillStyle = 'rgba(255,255,255,0.06)';
                ctx.beginPath();
                ctx.arc(cx - headR*0.05, cy - headR - 18, headR*0.1, 0, Math.PI*2);
                ctx.fill();

                if (charConfig.has_hairpin) {
                    ctx.strokeStyle = C.accent;
                    ctx.lineWidth = 1.8;
                    ctx.beginPath();
                    ctx.moveTo(cx - 14, cy - headR - 18);
                    ctx.lineTo(cx + 16, cy - headR - 24);
                    ctx.stroke();
                    ctx.fillStyle = C.accent;
                    ctx.beginPath();
                    ctx.arc(cx + 16, cy - headR - 24, 2.2, 0, Math.PI*2);
                    ctx.fill();
                    ctx.lineWidth = 1;
                }
            } else {
                // 僧人小头顶
                ctx.fillStyle = 'rgba(0,0,0,0.05)';
                ctx.beginPath();
                ctx.arc(cx + headR*0.05, cy - headR*0.35, headR*0.4, 0, Math.PI*2);
                ctx.fill();
            }

            // ===== 可爱大圆眼 =====
            [-1, 1].forEach(s => {
                const ex = cx + s*headR*0.25;
                const ey = cy - headR*0.05;
                const ew = headR*0.18;
                const eh = headR*0.22 * blinkState;

                // 眼白（大圆眼）
                ctx.fillStyle = '#fff';
                ctx.beginPath();
                ctx.ellipse(ex, ey, ew, eh, 0, 0, Math.PI*2);
                ctx.fill();
                ctx.strokeStyle = 'rgba(0,0,0,0.2)';
                ctx.lineWidth = 0.7;
                ctx.stroke();
                ctx.lineWidth = 1;

                if (blinkState > 0.1) {
                    // 大虹膜（动漫比例）
                    const irisR = ew*0.55;
                    const irisGrad = ctx.createRadialGradient(ex + ew*0.05, ey - eh*0.05, irisR*0.1, ex, ey, irisR);
                    irisGrad.addColorStop(0, '#5a4030');
                    irisGrad.addColorStop(0.5, '#3a2015');
                    irisGrad.addColorStop(1, '#120604');
                    ctx.fillStyle = irisGrad;
                    ctx.beginPath();
                    ctx.arc(ex + ew*0.05, ey - eh*0.03, irisR, 0, Math.PI*2);
                    ctx.fill();

                    // 瞳孔
                    ctx.fillStyle = '#000';
                    ctx.beginPath();
                    ctx.arc(ex + ew*0.05, ey - eh*0.03, irisR*0.38, 0, Math.PI*2);
                    ctx.fill();

                    // 主高光（大大圆圆的）
                    ctx.fillStyle = '#fff';
                    ctx.beginPath();
                    ctx.arc(ex + ew*0.18, ey - eh*0.18, ew*0.1, 0, Math.PI*2);
                    ctx.fill();
                    // 小副高光
                    ctx.fillStyle = 'rgba(255,255,255,0.5)';
                    ctx.beginPath();
                    ctx.arc(ex + ew*0.08, ey - eh*0.25, ew*0.04, 0, Math.PI*2);
                    ctx.fill();
                }
            });

            // ===== 小圆眉毛 =====
            [-1, 1].forEach(s => {
                const bx = cx + s*headR*0.24;
                const by = cy - headR*0.28;
                const browColor = charConfig.hair_style === 'none' ? 'rgba(0,0,0,0.28)' : C.hair;
                ctx.beginPath();
                ctx.moveTo(bx - headR*0.16, by + 2);
                ctx.quadraticCurveTo(bx, by - headR*0.06, bx + headR*0.16, by + 2);
                ctx.strokeStyle = browColor;
                ctx.lineWidth = 2.5;
                ctx.stroke();
                ctx.lineWidth = 1;
            });

            // ===== 小巧鼻子 =====
            ctx.fillStyle = C.skin_shadow;
            ctx.globalAlpha = 0.3;
            ctx.beginPath();
            ctx.arc(cx, cy + headR*0.1, headR*0.04, 0, Math.PI*2);
            ctx.fill();
            ctx.globalAlpha = 1;

            // ===== 小嘴巴（可爱） =====
            const mY = cy + headR*0.28;
            if (mouthOpen > 0.15) {
                // 张嘴说话
                const mw = headR*0.14;
                const mh = headR*0.04 + mouthOpen*headR*0.18;
                ctx.fillStyle = 'rgba(55,15,15,0.8)';
                ctx.beginPath();
                ctx.ellipse(cx, mY, mw, Math.max(mh, 3), 0, 0, Math.PI*2);
                ctx.fill();
                if (mouthOpen > 0.3) {
                    ctx.fillStyle = 'rgba(210,110,110,0.55)';
                    ctx.beginPath();
                    ctx.ellipse(cx, mY + mh*0.2, mw*0.45, mh*0.3, 0, 0, Math.PI*2);
                    ctx.fill();
                }
            } else {
                // 闭嘴 — 小弧线微笑
                ctx.beginPath();
                ctx.arc(cx, mY - headR*0.02, headR*0.1, 0.15*Math.PI, 0.85*Math.PI);
                ctx.strokeStyle = C.mouth;
                ctx.lineWidth = 1.8;
                ctx.stroke();
                ctx.lineWidth = 1;
            }

            // ===== 可爱腮红 =====
            [-1, 1].forEach(s => {
                const blushGrad = ctx.createRadialGradient(
                    cx + s*headR*0.42, cy + headR*0.16, 0,
                    cx + s*headR*0.42, cy + headR*0.16, headR*0.14
                );
                blushGrad.addColorStop(0, C.blush);
                blushGrad.addColorStop(1, 'rgba(255,150,170,0)');
                ctx.fillStyle = blushGrad;
                ctx.beginPath();
                ctx.arc(cx + s*headR*0.42, cy + headR*0.16, headR*0.14, 0, Math.PI*2);
                ctx.fill();
            });

            // ===== 小铭牌 =====
            const badgeY = bodyTop + 55;
            const badgeH = 22;
            const badgeW = Math.max(75, headR*1.5);
            ctx.fillStyle = 'rgba(255,255,255,0.1)';
            drawRoundRect(cx - badgeW/2, badgeY, badgeW, badgeH, 10);
            ctx.fill();
            ctx.fillStyle = C.badge_text;
            ctx.font = 'bold 10px "Microsoft YaHei", "PingFang SC", sans-serif';
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(charConfig.badge, cx, badgeY + badgeH/2);
            ctx.textAlign = 'start';
            ctx.textBaseline = 'alphabetic';

            // ===== 说话小泡泡 =====
            if (mouthOpen > 0.1) {
                const px = cx + headR + 15;
                const py = cy - headR - 8;
                // 小圆点脉冲
                for (let ring = 0; ring < 2; ring++) {
                    const phase = (time*0.06 + ring*0.5) % 1;
                    const r = 4 + phase*10;
                    const alpha = 0.25*(1 - phase);
                    ctx.strokeStyle = `rgba(255,180,80,${alpha})`;
                    ctx.lineWidth = 1;
                    ctx.beginPath();
                    ctx.arc(px, py, r, 0, Math.PI*2);
                    ctx.stroke();
                }
                ctx.fillStyle = 'rgba(255,180,80,0.5)';
                ctx.beginPath();
                ctx.arc(px, py, 3, 0, Math.PI*2);
                ctx.fill();
            }
        }

        /* drawCanvasCharacter end */

        

                function canvasAnimLoop() {
            // ====== Live2D 模式：眨眼+呼吸+口型（安静自然） + 导游手势（说话时） ======
            if (animMode === 'live2d') {
                time++;
                const sp = live2dSprite;
                const isSpk = isAudioPlaying && analyserNode;

                // —— 眨眼（含双眨） ——
                nextBlinkIn--;
                if (nextBlinkIn <= 0) {
                    blinkState = 0.02;
                    nextBlinkIn = 80 + Math.random() * 200;
                    if (Math.random() < 0.2 && !doubleBlinkTimer) {
                        doubleBlinkTimer = 12;
                    }
                }
                if (doubleBlinkTimer > 0) {
                    doubleBlinkTimer--;
                    if (doubleBlinkTimer === 0) blinkState = 0.02;
                }
                if (blinkState < 1) blinkState = Math.min(1, blinkState + 0.15);

                // —— 呼吸 ——
                breathPhase += 0.025;
                const breathVal = Math.sin(breathPhase) * (isSpk ? 0.55 : 0.35);

                // —— 音频驱动口型 ——
                if (isSpk) {
                    audioLevel = readAudioLevel();
                    mouthOpen += (audioLevel - mouthOpen) * 0.3;
                    // 每60帧输出一次口型值（调试用，确认后可删除）
                    if (time % 60 === 0) console.log('[Live2D] 说话中 mouthOpen:', mouthOpen.toFixed(3), 'audioLevel:', audioLevel.toFixed(3));
                } else {
                    mouthOpen += (0 - mouthOpen) * 0.18;
                }

                // ====== 导游手势系统（仅说话时驱动） ======
                let gesture;  // 当前姿势
                if (isSpk) {
                    returnToNeutral = false;
                    // 切换到下一个手势
                    if (gestureIndex < 0 || gestureTimer <= 0) {
                        const prevIdx = gestureIndex;
                        // 随机挑一个不同于上一个的手势
                        let nextIdx;
                        do { nextIdx = Math.floor(Math.random() * GUIDE_GESTURES.length); }
                        while (nextIdx === prevIdx && GUIDE_GESTURES.length > 1);
                        gestureIndex = nextIdx;
                        const g = GUIDE_GESTURES[nextIdx];
                        // from = 当前实际姿势, to = 新手势
                        fromGesture = fromGesture || NEUTRAL;
                        // 用上一帧的实际值作为过渡起点
                        fromGesture = {
                            bodyX: lastBodyX, bodyY: lastBodyY, headX: lastHeadX, headY: lastHeadY
                        };
                        toGesture = g;
                        gestureTimer = g.dur;
                        gestureProgress = 0;
                    }
                    gestureTimer--;
                    // 过渡进度 (ease-in-out)
                    const tRaw = 1 - (gestureTimer / (toGesture ? toGesture.dur : 60));
                    const t = tRaw < 0.5 ? 2*tRaw*tRaw : 1 - Math.pow(-2*tRaw + 2, 2)/2;
                    gestureProgress = tRaw;
                    if (fromGesture && toGesture) {
                        const lerp = (a, b) => a + (b - a) * t;
                        gesture = {
                            bodyX: lerp(fromGesture.bodyX, toGesture.bodyX),
                            bodyY: lerp(fromGesture.bodyY, toGesture.bodyY),
                            headX: lerp(fromGesture.headX, toGesture.headX),
                            headY: lerp(fromGesture.headY, toGesture.headY),
                        };
                    }
                } else {
                    // 不说话：平滑回到中立姿势
                    if (!returnToNeutral && (lastBodyX || lastBodyY || lastHeadX || lastHeadY)) {
                        returnToNeutral = true;
                        fromGesture = {
                            bodyX: lastBodyX, bodyY: lastBodyY, headX: lastHeadX, headY: lastHeadY
                        };
                        toGesture = NEUTRAL;
                        gestureProgress = 0;
                        gestureTimer = 40;  // 40帧回到中立
                    }
                    if (returnToNeutral && fromGesture && toGesture) {
                        gestureTimer--;
                        const tRaw = 1 - (gestureTimer / 40);
                        const t = Math.min(1, Math.max(0, tRaw < 0.5 ? 2*tRaw*tRaw : 1 - Math.pow(-2*tRaw + 2, 2)/2));
                        const lerp = (a, b) => a + (b - a) * t;
                        gesture = {
                            bodyX: lerp(fromGesture.bodyX, toGesture.bodyX),
                            bodyY: lerp(fromGesture.bodyY, toGesture.bodyY),
                            headX: lerp(fromGesture.headX, toGesture.headX),
                            headY: lerp(fromGesture.headY, toGesture.headY),
                        };
                        if (gestureTimer <= 0) {
                            returnToNeutral = false;
                            fromGesture = null;
                            toGesture = null;
                            gestureIndex = -1;
                        }
                    }
                }
                // 没有手势时用中立姿势
                if (!gesture) gesture = NEUTRAL;

                // 说话时微笑眼
                const eyeSmile = isSpk ? 0.25 + audioLevel * 0.35 : 0;
                const browTalk = isSpk ? audioLevel * 0.4 : 0;

                // 更新 last 值用于下一帧的过渡起点
                lastBodyX = gesture.bodyX; lastBodyY = gesture.bodyY;
                lastHeadX = gesture.headX; lastHeadY = gesture.headY;

                // ====== 写入所有 Live2D 参数 ======
                if (sp && typeof sp.setParameterValueById === 'function') {
                    const setP = (id, v, w) => { try { sp.setParameterValueById(id, v, w || 1); } catch(e) {} };
                    // 口型（最重要，独立写以确保生效）
                    try { sp.setParameterValueById('ParamMouthOpenY', mouthOpen, 1); } catch(e) {}
                    setP('ParamEyeLOpen', blinkState);
                    setP('ParamEyeROpen', blinkState);
                    setP('ParamBreath', breathVal);
                    setP('ParamBodyAngleX', gesture.bodyX);
                    setP('ParamBodyAngleY', gesture.bodyY);
                    setP('ParamAngleX', gesture.headX);
                    setP('ParamAngleY', gesture.headY);
                    setP('ParamAngleZ', 0);
                    // 手臂始终内收（负值=内收/下垂，避免外张难看）
                    setP('ParamArmLA', -0.08, 0.8);
                    setP('ParamArmRA', -0.08, 0.8);
                    setP('ParamArmLB', -0.12, 0.8);
                    setP('ParamArmRB', -0.12, 0.8);
                    setP('ParamHandAngleL', -0.04, 0.6);
                    setP('ParamHandAngleR', -0.04, 0.6);
                    setP('ParamEyeBallX', 0);
                    setP('ParamEyeBallY', 0);
                    if (isSpk) {
                        setP('ParamEyeLSmile', eyeSmile);
                        setP('ParamEyeRSmile', eyeSmile);
                        setP('ParamBrowLY', browTalk);
                        setP('ParamBrowRY', browTalk);
                    } else {
                        setP('ParamEyeLSmile', 0);
                        setP('ParamEyeRSmile', 0);
                        setP('ParamBrowLY', 0);
                        setP('ParamBrowRY', 0);
                    }
                }
                animFrameId = requestAnimationFrame(canvasAnimLoop);
                return;
            }
            if (animMode !== 'canvas2d') return;
            time++;

            // ====== 眨眼逻辑（增强） ======
            nextBlinkIn--;
            if (nextBlinkIn <= 0) {
                blinkState = 0.05;
                nextBlinkIn = 100 + Math.random() * 250;
                if (Math.random() < 0.2) {
                    setTimeout(() => { if (blinkState > 0.5) blinkState = 0.05; }, 150);
                }
            }
            if (blinkState < 1) {
                blinkState = Math.min(1, blinkState + 0.12);
            }

            // ====== 音频驱动口型 ======
            if (isAudioPlaying && analyserNode) {
                audioLevel = readAudioLevel();
                mouthOpen += (audioLevel - mouthOpen) * 0.3;
            } else {
                mouthOpen += (0 - mouthOpen) * 0.18;
            }

            // Live2D 参数驱动（如果有）
            if (animMode === 'live2d' && live2dSprite) {
                try {
                    if (typeof live2dSprite.setParameterValueById === 'function') {
                        live2dSprite.setParameterValueById('ParamMouthOpenY', mouthOpen, 1);
                    }
                } catch (e) {}
            }

            drawCanvasCharacter();
            animFrameId = requestAnimationFrame(canvasAnimLoop);
        }

        function stopAnimation() {
            if (animFrameId) { cancelAnimationFrame(animFrameId); animFrameId = null; }
            animMode = 'init';
        }

        /** ============ 状态管理 ============ **/
        let live2dSprite = null;
        let live2dReady = false;
        let live2dLoading = false;

        function setDigitalHumanSpeaking(isSpeaking) {
            if (isSpeaking) { statusDot.classList.add('speaking'); targetMouth = 1; }
            else            { statusDot.classList.remove('speaking'); targetMouth = 0; }
        }

        function showDhState(state) {
            dhInfo.style.display = 'none';
            dhSpinner.style.display = 'none';
            if (state === 'tencent') {
                if (tencentDhFrame) tencentDhFrame.style.display = 'block';
                live2dCanvas.style.display = 'none';
                return;
            }
            if (state === 'info')    { dhInfo.style.display = 'block'; return; }
            if (state === 'loading') { dhSpinner.style.display = 'block'; return; }
            if (state === 'canvas') {
                // 显示 WebGL canvas
                if (animMode === 'live2d') {
                    const glCanvas = document.getElementById('live2dWebGLCanvas');
                    if (glCanvas) glCanvas.style.display = 'block';
                } else {
                    live2dCanvas.style.display = 'block';
                }
                dhInfo.style.display = 'none';
                dhSpinner.style.display = 'none';
            }
        }

        /** ============ 静音控制 ============ */
        let isMuted = false;
        const muteBtn = document.getElementById('muteBtn');

        function toggleMute() {
            isMuted = !isMuted;
            if (isMuted) {
                muteBtn.textContent = '🔇';
                muteBtn.classList.add('muted');
                postTencentDigitalHuman('tencent-dh-stop');
                if (window.speechSynthesis) {
                    window.speechSynthesis.cancel();
                }
                isAudioPlaying = false;
            } else {
                muteBtn.textContent = '🔊';
                muteBtn.classList.remove('muted');
            }
        }

        /** ============ 数字人说话: 音频振幅驱动口型 ============ **/
        let audioCtx = null;       // 全局 AudioContext（按需创建）
        let analyserNode = null;   // AnalyserNode（当前播放时有效）
        let analyserData = null;   // Uint8Array 缓存
        let isAudioPlaying = false;
        let audioLevel = 0;        // 当前音频振幅 0-1

        /** 获取或创建全局 AudioContext */
        function postTencentDigitalHuman(type, payload) {
            if (!tencentDhFrame || !tencentDhFrame.contentWindow) return false;
            tencentDhFrame.contentWindow.postMessage(Object.assign({ type: type }, payload || {}), '*');
            return true;
        }

        window.addEventListener('message', function(event) {
            const msg = event.data || {};
            if (msg.type === 'tencent-dh-status') {
                console.log('[TencentDH]', msg.status, msg.detail || '');
            }
        });

        function getAudioCtx() {
            if (!audioCtx) {
                audioCtx = new (window.AudioContext || window.webkitAudioContext)();
            }
            if (audioCtx.state === 'suspended') {
                audioCtx.resume();
            }
            return audioCtx;
        }
        /** 从 AnalyserNode 读取归一化振幅 (RMS, 0-1) */
        function readAudioLevel() {
            if (!analyserNode || !analyserData) return 0;
            analyserNode.getByteTimeDomainData(analyserData);
            // 计算 RMS (Root Mean Square) over time-domain samples
            let sumSq = 0;
            for (let i = 0; i < analyserData.length; i++) {
                // time-domain 值范围 0-255, 中心线 128
                const norm = (analyserData[i] - 128) / 128;
                sumSq += norm * norm;
            }
            const rms = Math.sqrt(sumSq / analyserData.length);
            // 映射: silence≈0, normal speech≈0.05-0.3, shout≈0.5+
            // 用非线性曲线让口型更自然
            return Math.min(1, rms * 3.5);
        }

        async function speakDigitalHuman(text) {
            if (!text) return;
            // 静音时只显示文字，不触发语音和口型动画
            if (isMuted) return;
            if (TENCENT_DIGITAL_HUMAN_ENABLED) {
                setDigitalHumanSpeaking(true);
                postTencentDigitalHuman('tencent-dh-speak', { text: text, volume: TENCENT_DH_VOLUME });
                const speakingMs = Math.min(18000, Math.max(2500, text.length * 220));
                setTimeout(function() { setDigitalHumanSpeaking(false); }, speakingMs);
                return;
            }
            // Canvas 2D 已经启动，无需等待
            setDigitalHumanSpeaking(true);

            // 尝试百度TTS → 降级浏览器TTS
            try {
                var ttsUrl = '/api/tts?text=' + encodeURIComponent(text);
                var audioResp = await fetch(ttsUrl);

                if (audioResp.ok && audioResp.headers.get('Content-Type').includes('audio')) {
                    var audioBlob = await audioResp.blob();
                    var audioUrl = URL.createObjectURL(audioBlob);
                    var audio = new Audio(audioUrl);

                    // ====== Web Audio API 音频分析管线 ======
                    var ctx = getAudioCtx();
                    var source = ctx.createMediaElementSource(audio);
                    analyserNode = ctx.createAnalyser();
                    analyserNode.fftSize = 256;          // 低延迟
                    analyserNode.smoothingTimeConstant = 0.4;  // 适度平滑
                    analyserData = new Uint8Array(analyserNode.frequencyBinCount); // 128
                    source.connect(analyserNode);
                    analyserNode.connect(ctx.destination);
                    isAudioPlaying = true;

                    // 播放
                    await new Promise(function(resolve, reject) {
                        audio.onended = function() {
                            isAudioPlaying = false;
                            analyserNode = null;
                            analyserData = null;
                            URL.revokeObjectURL(audioUrl);
                            resolve();
                        };
                        audio.onerror = function() {
                            isAudioPlaying = false;
                            analyserNode = null;
                            analyserData = null;
                            URL.revokeObjectURL(audioUrl);
                            reject(new Error('Audio playback failed'));
                        };
                        audio.play().catch(reject);
                    });
                    URL.revokeObjectURL(audioUrl);
                } else {
                    throw new Error('TTS returned non-audio');
                }
            } catch(e) {
                console.warn('[TTS] 百度TTS失败, 降级浏览器语音:', e.message);
                isAudioPlaying = false;
                analyserNode = null;
                // 降级: 浏览器 SpeechSynthesis（无法精确口型, 使用简单开合）
                if (window.speechSynthesis.speaking) window.speechSynthesis.cancel();
                var clean = text.replace(/[\\u{1F300}-\\u{1FAFF}\\u{2600}-\\u{27BF}\\u{2702}-\\u{27B0}\\u{1F600}-\\u{1F64F}\\u{200D}]/gu, '');
                var u = new SpeechSynthesisUtterance(clean);
                u.lang = 'zh-CN'; u.rate = 0.95;
                try {
                    u.voice = speechSynthesis.getVoices().find(function(v) {
                        return v.name.includes('Xiaoxiao') || v.lang.startsWith('zh-CN');
                    }) || u.voice;
                } catch(ex) {}
                u.onstart = function() { setDigitalHumanSpeaking(true); isAudioPlaying = true; };
                u.onend = u.onerror = function() { setDigitalHumanSpeaking(false); isAudioPlaying = false; };
                await new Promise(function(resolve) {
                    u.onend = function() { isAudioPlaying = false; resolve(); };
                    u.onerror = function() { isAudioPlaying = false; resolve(); };
                    speechSynthesis.speak(u);
                });
            }

            setDigitalHumanSpeaking(false);
            isAudioPlaying = false;
        }

        /** ============ 页面加载初始化 ============ **/
        // 直接加载 Live2D，轮询等待依赖库就绪
        function waitForLibraries(timeoutMs = 15000) {
            const start = Date.now();
            return new Promise(function(resolve, reject) {
                function check() {
                    const PIXI = window.PIXI;
                    const EasyLive2d = null;
                    if (PIXI && EasyLive2d && typeof EasyLive2d.create === 'function') {
                        console.log('[Live2D] 库已就绪, 耗时:', Date.now() - start, 'ms');
                        resolve();
                    } else if (Date.now() - start > timeoutMs) {
                        reject(new Error('Live2D 库加载超时'));
                    } else {
                        setTimeout(check, 100);
                    }
                }
                check();
            });
        }

        (function initDigitalHuman() {
            if (TENCENT_DIGITAL_HUMAN_ENABLED) {
                animMode = 'tencent';
                showDhState('tencent');
                console.log('[TencentDH] 腾讯云 H5 数字人已接入');
                return;
            }
            showDhState('loading');
            // 等 DOMContentLoaded 后再加载：此时 defer 脚本已执行完毕
            if (document.readyState === 'loading') {
                document.addEventListener('DOMContentLoaded', initLive2D);
            } else {
                initLive2D();
            }
        })();

        async function initLive2D() {
            console.log('[Live2D] 正在初始化...');
            try {
                // 腾讯云数字人已接管，本地模型初始化保留为空兜底
                console.log('[Live2D] 等待库加载...');
                await waitForLibraries();
                console.log('[Live2D] 检查模型文件...');
                const resp = await fetch('/assets/{{ model_path }}', { method: 'HEAD' });
                console.log('[Live2D] 模型文件检查结果:', resp.status, resp.ok);
                if (!resp.ok) throw new Error('模型文件不存在');
                const PIXI = window.PIXI;
                const EasyLive2d = null;
                console.log('[Live2D] PIXI:', !!PIXI, 'EasyLive2d:', !!EasyLive2d, 'create:', typeof EasyLive2d?.create);
                if (!PIXI || !EasyLive2d) throw new Error('Live2D 库未加载');
                // 创建新 canvas 用于 WebGL
                const dhWrap = document.getElementById('dhWrap');
                const live2dWebGLCanvas = document.createElement('canvas');
                live2dWebGLCanvas.id = 'live2dWebGLCanvas';
                live2dWebGLCanvas.style.cssText = 'width:100%;height:100%;position:absolute;top:0;left:0;z-index:3;';
                dhWrap.appendChild(live2dWebGLCanvas);

                console.log('[Live2D] 创建 PIXI.Application (WebGL)...');
                const app = new PIXI.Application();
                await app.init({
                    canvas: live2dWebGLCanvas,
                    resizeTo: dhWrap,
                    backgroundAlpha: 0,
                    antialias: true
                });
                // 暖色渐变背景（5层半透明叠加）
                const wrapW = dhWrap.clientWidth;
                const wrapH = dhWrap.clientHeight;
                const bgGrad = new PIXI.Graphics();
                const colors = [0xfdf6ee, 0xfaf0e4, 0xf5ead8, 0xf0e4d0, 0xebe0ca];
                const bandH = Math.ceil(wrapH / colors.length);
                colors.forEach((c, i) => {
                    bgGrad.rect(0, i * bandH, wrapW, bandH + 1).fill({ color: c });
                });
                app.stage.addChildAt(bgGrad, 0);
                console.log('[Live2D] PIXI.Application 初始化完成');
                if (typeof EasyLive2d.create === 'function') {
                    console.log('[Live2D] 调用 EasyLive2d.create...');
                    live2dSprite = await EasyLive2d.create({ app: app, modelPath: '/assets/{{ model_path }}' });
                    console.log('[Live2D] EasyLive2d.create 完成, sprite:', !!live2dSprite);

                    // 缩放：宽度填满，重心偏上
                    const modelW = live2dSprite.getLocalModelWidth();
                    const modelH = live2dSprite.getLocalModelHeight();
                    const fitScale = wrapW / modelW * 2.3;  // 100% 宽度
                    live2dSprite.scale.set(fitScale);
                    live2dSprite.anchor && live2dSprite.anchor.set(0.5, 0.455);
                    live2dSprite.x = wrapW / 2;
                    live2dSprite.y = wrapH * 0.45;
                    console.log('[Live2D] 模型缩放: model=', modelW, 'x', modelH, 'scale=', fitScale);

                    // 显示 Live2D WebGL
                    const glCanvas = document.getElementById('live2dWebGLCanvas');
                    if (glCanvas) glCanvas.style.display = 'block';
                    animMode = 'live2d';
                    live2dReady = true;
                    dhInfo.style.display = 'none';
                    dhSpinner.style.display = 'none';
                    // 启动动画循环（驱动口型同步 & 眨眼）
                    canvasAnimLoop();
                    console.log('[Live2D] 初始化成功');
                }
            } catch(e) {
                console.error('[Live2D] 初始化失败:', e.message || e, e.stack || '');
                dhSpinner.style.display = 'none';
                dhInfo.style.display = 'block';
                dhInfoText.textContent = 'Live2D 加载失败，请刷新页面重试';
            }
        }

        // ==================== 原有聊天逻辑 ====================
        let recognition = null;
        let isLoadingPref = false;
        const msgCon = document.getElementById('msgCon');
        const qInput = document.getElementById('qInput');
        let sessionId = localStorage.getItem('session_id') || Date.now().toString();
        localStorage.setItem('session_id', sessionId);

        function fillQ(text){ qInput.value = text; sendChat(); }

        async function requestChatStream(message, onText) {
            const res = await fetch("/chat-stream-api", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({"query": message, "session_id": sessionId})
            });
            if (!res.ok || !res.body) throw new Error("stream unavailable");
            const reader = res.body.getReader();
            const decoder = new TextDecoder();
            let buffer = "";
            let answer = "";
            let oralText = "";
            while (true) {
                const chunk = await reader.read();
                if (chunk.done) break;
                buffer += decoder.decode(chunk.value, {stream: true});
                const lines = buffer.split("\\n");
                buffer = lines.pop();
                for (const line of lines) {
                    if (!line.trim()) continue;
                    const data = JSON.parse(line);
                    if (data.delta) {
                        answer += data.delta;
                        onText(answer);
                    }
                    if (data.done) {
                        answer = data.answer || answer;
                        oralText = data.oral_text || answer;
                        onText(answer);
                    }
                }
            }
            return {answer: answer, oral_text: oralText || answer};
        }

        async function requestChat(message, onText) {
            try {
                return await requestChatStream(message, onText);
            } catch(e) {
                let res = await fetch("/chat-api",{
                    method:"POST",
                    headers:{"Content-Type":"application/json"},
                    body:JSON.stringify({"query":message, "session_id": sessionId})
                });
                let data = await res.json();
                const answer = data.answer || data.reply || "";
                onText(answer);
                return {answer: answer, oral_text: data.oral_text || answer};
            }
        }

        async function sendChat(){
            let q = qInput.value.trim();
            if(!q) return;
            msgCon.innerHTML += `<div class="msg user">${escapeHtml(q)}</div>`;
            qInput.value = "";
            setDigitalHumanSpeaking(true);
            const thinkingId = showThinking();
            const botMsg = document.createElement("div");
            botMsg.className = "msg bot";
            let botInserted = false;
            const updateBot = (text) => {
                removeThinking(thinkingId);
                if (!botInserted) {
                    msgCon.appendChild(botMsg);
                    botInserted = true;
                }
                botMsg.textContent = text;
                msgCon.scrollTop = msgCon.scrollHeight;
            };
            try{
                let data = await requestChat(q, updateBot);

                // 千帆oral_text → TTS朗读
                await speakDigitalHuman(data.oral_text || data.answer);
            }catch(e){
                removeThinking(thinkingId);
                msgCon.innerHTML += `<div class="msg bot">网络开小差了，请稍后再试～</div>`;
            }
            setTimeout(()=>setDigitalHumanSpeaking(false), 1500);
        }

        async function sendCustomMessage(message) {
            msgCon.innerHTML += `<div class="msg user">${escapeHtml(message)}</div>`;
            msgCon.scrollTop = msgCon.scrollHeight;
            const thinkingId = showThinking();
            setDigitalHumanSpeaking(true);
            const botMsg = document.createElement("div");
            botMsg.className = "msg bot";
            let botInserted = false;
            const updateBot = (text) => {
                removeThinking(thinkingId);
                if (!botInserted) {
                    msgCon.appendChild(botMsg);
                    botInserted = true;
                }
                botMsg.textContent = text;
                msgCon.scrollTop = msgCon.scrollHeight;
            };
            try {
                let data = await requestChat(message, updateBot);

                await speakDigitalHuman(data.oral_text || data.answer);
            } catch(e) {
                removeThinking(thinkingId);
                msgCon.innerHTML += `<div class="msg bot">网络错误，请重试</div>`;
            }
            setDigitalHumanSpeaking(false);
        }

        async function getPersonalizedRecommendation(preference) {
            if (isLoadingPref) return;
            isLoadingPref = true;
            const thinkingId = showThinking();
            setDigitalHumanSpeaking(true);
            try {
                let res = await fetch("/api/recommend", {
                    method: "POST",
                    headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({preference: preference, session_id: sessionId})
                });
                let data = await res.json();
                removeThinking(thinkingId);
                if (data.code === 200) {
                    msgCon.innerHTML += `<div class="msg bot">${escapeHtml(data.data.reply)}</div>`;
                    msgCon.scrollTop = msgCon.scrollHeight;
                    await speakDigitalHuman(data.data.reply);
                } else {
                    let followUp = `我是${preference}，请为我推荐合适的游览路线和景点。`;
                    await sendCustomMessage(followUp);
                }
            } catch(e) {
                removeThinking(thinkingId);
                msgCon.innerHTML += `<div class="msg bot">获取推荐失败，小灵直接为您服务～</div>`;
            }
            isLoadingPref = false;
            setDigitalHumanSpeaking(false);
        }

        function showThinking(){
            const id = 'thinking_' + Date.now();
            msgCon.innerHTML += `<div class="msg bot" id="${id}">🤔 小灵思考中...</div>`;
            msgCon.scrollTop = msgCon.scrollHeight;
            return id;
        }

        function removeThinking(id){
            const el = document.getElementById(id);
            if(el) el.remove();
        }

        function escapeHtml(text){
            if (!text) return '';
            const div = document.createElement('div');
            div.textContent = text;
            return div.innerHTML;
        }

        function toggleVoice(){
            if(!('webkitSpeechRecognition' in window || 'SpeechRecognition' in window)){
                alert("您的浏览器不支持语音输入，请使用Chrome浏览器");
                return;
            }
            const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
            if(recognition){
                recognition.stop();
                recognition = null;
                document.getElementById('voiceBtn').style.background = '#ff9800';
                document.getElementById('voiceBtn').innerHTML = '🎤 语音';
                return;
            }
            recognition = new SpeechRecognition();
            recognition.lang = 'zh-CN';
            recognition.interimResults = false;
            recognition.continuous = false;
            recognition.onstart = () => {
                document.getElementById('voiceBtn').style.background = '#f44336';
                document.getElementById('voiceBtn').innerHTML = '🔴 聆听中';
            };
            recognition.onresult = (event) => {
                const text = event.results[0][0].transcript;
                qInput.value = text;
                sendChat();
                recognition = null;
                document.getElementById('voiceBtn').style.background = '#ff9800';
                document.getElementById('voiceBtn').innerHTML = '🎤 语音';
            };
            recognition.onerror = () => {
                recognition = null;
                document.getElementById('voiceBtn').style.background = '#ff9800';
                document.getElementById('voiceBtn').innerHTML = '🎤 语音';
            };
            recognition.onend = () => {
                recognition = null;
                document.getElementById('voiceBtn').style.background = '#ff9800';
                document.getElementById('voiceBtn').innerHTML = '🎤 语音';
            };
            recognition.start();
        }

        // 绑定个性化选项点击事件
        document.querySelectorAll('.pref-item').forEach(item => {
            item.addEventListener('click', () => {
                const preference = item.getAttribute('data-pref');
                getPersonalizedRecommendation(preference);
            });
        });

        qInput.addEventListener("keydown", e => { if(e.key === "Enter") sendChat(); });
    </script>
</body>
''', design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(),
       char_config_json=char_config_json,
       all_chars_json=all_chars_json,
       current_char_key=current_char_key,
       greeting=greeting.replace('\n', '<br>'),
       model_path=LIVE2D_MODEL_PATH,
       tencent_dh_volume=str(dh_config.get("volume", "1")),
       tencent_dh_url=build_tencent_dh_bridge_url(dh_config))


# ====================== API接口 ======================
# ====================== 百度TTS代理接口 ======================
@app.route("/api/tts")
def api_tts():
    """百度TTS代理: text → WAV音频 (带本地缓存)
    旧本地语音兜底接口；当前前台数字人由腾讯云文本驱动。
    """
    from flask import send_file
    import hashlib

    text = request.args.get("text", "").strip()
    if not text:
        return jsonify({"error": "text required"}), 400

    # 限制长度 (Baidu短文本TTS限制2048 GBK字节)
    text_bytes = text.encode("utf-8")
    if len(text_bytes) > 2000:
        text_bytes = text_bytes[:2000]
        text = text_bytes.decode("utf-8", errors="ignore")

    # SHA1缓存避免重复合成
    cache_key = hashlib.sha1(text.encode("utf-8")).hexdigest()
    cache_path = os.path.join(TTS_CACHE_DIR, f"{cache_key}.wav")
    if os.path.exists(cache_path):
        logger.info(f"[TTS cache hit] {cache_path}")
        return send_file(cache_path, mimetype="audio/wav")

    # 调用百度TTS
    # 鉴权方式1: access_token参数 (与千帆使用相同token)
    # 鉴权方式2: tok参数 (bce-v3 token)
    cuid = "lingshan_dh_" + hashlib.md5(text.encode("utf-8")[:16]).hexdigest()[:8]
    params = f"tok={TOKEN}&cuid={cuid}&{TTS_PARAMS}&tex={requests.utils.quote(text)}"
    full_url = f"{TTS_ENDPOINT}?{params}"

    try:
        logger.info(f"[TTS] 请求: text={text[:50]}...")
        resp = requests.get(full_url, timeout=15, headers={
            "Authorization": f"Bearer {TOKEN}"
        })

        if resp.status_code == 200:
            content_type = resp.headers.get("Content-Type", "")
            if "audio" in content_type:
                with open(cache_path, "wb") as f:
                    f.write(resp.content)
                logger.info(f"[TTS] 成功: {cache_path} ({len(resp.content)} bytes)")
                return send_file(cache_path, mimetype="audio/wav")
            else:
                err_text = resp.text[:300] if resp.text else "unknown"
                logger.warning(f"[TTS] Baidu返回非音频: {err_text}")

                # 尝试鉴权方式2: POST + Bearer
                resp2 = requests.post(full_url, timeout=15, headers={
                    "Authorization": f"Bearer {TOKEN}",
                    "Content-Type": "application/json",
                    "Accept": "audio/wav"
                })
                if resp2.status_code == 200 and "audio" in resp2.headers.get("Content-Type", ""):
                    with open(cache_path, "wb") as f:
                        f.write(resp2.content)
                    logger.info(f"[TTS] POST方式成功: {cache_path}")
                    return send_file(cache_path, mimetype="audio/wav")

                return jsonify({"error": "TTS synthesis failed", "detail": err_text}), 502
        else:
            logger.error(f"[TTS] HTTP error: {resp.status_code} {resp.text[:200]}")
            return jsonify({"error": f"TTS HTTP {resp.status_code}"}), 502
    except Exception as e:
        logger.error(f"[TTS] 异常: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/recommend", methods=["POST"])
def api_recommend():
    try:
        data = request.get_json()
        preference = data.get("preference", "")
        session_id = data.get("session_id", str(uuid.uuid4()))

        if preference in PERSONALIZATION_OPTIONS:
            option = PERSONALIZATION_OPTIONS[preference]
            route = LINGSHAN_KB.get(option["route"], "一日游路线")

            reply = f"""🌟 根据您的{preference}偏好，小灵为您推荐：

📍 **推荐路线**：{route}

📖 **讲解重点**：{option['guide_style']}

📸 **特色亮点**：\n"""
            for highlight in option["highlights"]:
                reply += f"   • {highlight}\n"
            reply += f"\n💡 小贴士：{get_tips_for_preference(preference)}"

            # 同时调用AI获取更详细的回答
            ai_result = call_baidu_api(f"我是{preference}，请为我推荐合适的游览路线和景点，要求详细一些。", session_id)
            if ai_result:
                reply = ai_result.get("answer", ai_result) if isinstance(ai_result, dict) else ai_result

            return jsonify({"code": 200, "data": {"reply": reply}})
        return jsonify({"code": 404, "message": "未找到该偏好"})
    except Exception as e:
        return jsonify({"code": 500, "message": str(e)})


@app.route("/chat-stream-api", methods=["POST"])
def chat_stream_api():
    data = request.get_json() or {}
    query = data.get("query", "")
    session_id = data.get("session_id", session.get("user_id"))
    if not session_id:
        session_id = str(uuid.uuid4())
        session["user_id"] = session_id

    def generate():
        final_answer = ""
        final_oral_text = ""
        try:
            local_answer = search_local_knowledge(query)
            if local_answer:
                final_answer = local_answer
                final_oral_text = local_answer
                result = {"answer": final_answer, "oral_text": final_oral_text}
                set_cached_reply(query, result)
                yield json_stream_line({"delta": final_answer})
                yield json_stream_line({"done": True, "answer": final_answer, "oral_text": final_oral_text})
                record_chat(query, final_answer)
                return

            cached_answer = get_cached_reply(query)
            if cached_answer:
                final_answer = cached_answer.get("answer", "")
                final_oral_text = cached_answer.get("oral_text", final_answer)
                yield json_stream_line({"delta": final_answer})
                yield json_stream_line({"done": True, "answer": final_answer, "oral_text": final_oral_text})
                record_chat(query, final_answer)
                return

            for event in iter_baidu_api_stream(query, session_id):
                if event.get("delta"):
                    yield json_stream_line({"delta": event["delta"]})
                if event.get("done"):
                    final_answer = event.get("answer", "")
                    final_oral_text = event.get("oral_text", final_answer)
                    yield json_stream_line({"done": True, "answer": final_answer, "oral_text": final_oral_text})

            if final_answer:
                set_cached_reply(query, {"answer": final_answer, "oral_text": final_oral_text or final_answer})
                record_chat(query, final_answer)
            else:
                fallback = get_ai_reply(query, session_id)
                final_answer = fallback.get("answer", "") if isinstance(fallback, dict) else str(fallback)
                final_oral_text = fallback.get("oral_text", final_answer) if isinstance(fallback, dict) else final_answer
                yield json_stream_line({"delta": final_answer})
                yield json_stream_line({"done": True, "answer": final_answer, "oral_text": final_oral_text})
                record_chat(query, final_answer)
        except Exception as e:
            logger.error(f"chat-stream-api error: {e}", exc_info=True)
            yield json_stream_line({"error": "stream failed"})

    return Response(stream_with_context(generate()), mimetype="application/x-ndjson")


@app.route("/chat-api", methods=["POST"])
def chat_api():
    try:
        data = request.get_json()
        query = data.get("query", "")
        session_id = data.get("session_id", session.get("user_id"))
        if not session_id:
            session_id = str(uuid.uuid4())
            session["user_id"] = session_id

        result = get_ai_reply(query, session_id)
        answer = result.get("answer", "") if isinstance(result, dict) else str(result)
        oral_text = result.get("oral_text", answer) if isinstance(result, dict) else ""

        record_chat(query, answer)

        return jsonify({"answer": answer, "oral_text": oral_text})
    except Exception as e:
        logger.error(f"chat-api错误: {e}")
        return jsonify({"answer": "🙏 小灵暂时走神了，请稍后再试～", "oral_text": ""})


# ====================== 游客动态 ======================
@app.route('/dynamic')
def dynamic():
    login_user = get_login_user()
    return render_template_string('''
<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width"><title>游客动态</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}
:root{--gold:#C9A96E;--dark:#C41A1A;--bg:#FDFAF6;--border:#E8E0D5;}
body{font-family:"Noto Serif SC","STSong","Songti SC","Microsoft YaHei",sans-serif;background:var(--bg);padding:0;min-height:100vh;color:#3a3a3a;}
.container{max-width:800px;margin:0 auto;padding:20px;}
.new-post{background:#fff;padding:20px;border-radius:8px;margin-bottom:20px;box-shadow:0 2px 12px rgba(0,0,0,0.04);border:1px solid var(--border);}
textarea{width:100%;height:100px;padding:14px;border-radius:6px;border:1px solid var(--border);resize:none;font-size:13px;font-family:inherit;background:#fcfcf9;transition:border-color 0.3s;}
textarea:focus{border-color:var(--gold);outline:none;}
.post-card{background:#fff;padding:20px;border-radius:8px;margin-bottom:14px;box-shadow:0 2px 8px rgba(0,0,0,0.03);border:1px solid var(--border);}
.author{color:var(--dark);font-weight:600;cursor:pointer;font-size:14px;}
.comment-item{padding:10px 14px;background:var(--bg);border-radius:6px;margin-top:10px;border:1px solid var(--border);}
.like-btn{color:var(--text-muted);cursor:pointer;margin-left:10px;transition:color 0.2s;}
.like-btn:hover{color:var(--gold);}
input{padding:10px 14px;width:75%;border-radius:20px;border:1px solid var(--border);margin-top:10px;font-family:inherit;font-size:13px;}
input:focus{border-color:var(--gold);outline:none;}
button{padding:8px 20px;background:var(--dark);color:#fff;border:none;border-radius:20px;cursor:pointer;font-family:inherit;font-size:13px;letter-spacing:0.5px;transition:all 0.3s;}
button:hover{background:var(--gold);}
</style>
</head><body>{{nav|safe}}
<div class="container">
    {% if login_user %}
    <div class="new-post"><h4>📝 分享我的灵山之旅</h4><textarea id="postText" placeholder="分享游玩感受..."></textarea><button onclick="publishPost()">发布动态</button></div>
    {% else %}<div style="text-align:center;padding:30px;background:#fff;border-radius:20px;">请先登录后发布动态</div>{% endif %}
    {% for idx,item in enumerate(dynamic_list) %}
    <div class="post-card"><span class="author" onclick="goUser('{{item.uid}}')">{{item.uid}}</span><span style="color:var(--text-muted);font-size:12px;margin-left:10px;">{{item.time}}</span>
    <div style="margin:12px 0;">{{item.content}}</div>
    <div>{% for c in item.comments %}<div class="comment-item"><span class="author" onclick="goUser('{{c.uid}}')">{{c.uid}}</span>：{{c.text}}<span class="like-btn" onclick="doLike({{idx}},{{loop.index0}})">👍 {{c.likes}}</span></div>{% endfor %}</div>
    {% if login_user %}<input type="text" id="c{{idx}}" placeholder="写下评论..."><button onclick="addComment({{idx}})">评论</button>{% endif %}</div>{% endfor %}
</div>
<script>
function goUser(uid){window.location.href="/user/"+uid;}
async function publishPost(){let v=document.getElementById("postText").value.trim();if(!v)return;await fetch("/publish-post",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({content:v})});location.reload();}
async function addComment(i){let v=document.getElementById("c"+i).value.trim();if(!v)return;await fetch("/add-comment",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({idx:i,text:v})});location.reload();}
async function doLike(p,c){await fetch("/like-comment",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({pidx:p,cidx:c})});location.reload();}
{{footer|safe}}
</script></body>''', design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), dynamic_list=dynamic_list, login_user=login_user, enumerate=enumerate)


@app.route('/publish-post', methods=["POST"])
def publish_post():
    user = get_login_user()
    if not user: return "no login"
    data = request.get_json()
    dynamic_list.append(
        {"uid": user, "time": datetime.datetime.now().strftime("%m-%d %H:%M"), "content": data["content"],
         "comments": [{"uid": user, "text": "支持！👍", "likes": 0}]})
    save_data(DYNAMIC_FILE, dynamic_list)
    return "ok"


@app.route('/add-comment', methods=["POST"])
def add_comment():
    user = get_login_user()
    if not user: return "no login"
    data = request.get_json()
    dynamic_list[data["idx"]]["comments"].append({"uid": user, "text": data["text"], "likes": 0})
    save_data(DYNAMIC_FILE, dynamic_list)
    return "ok"


@app.route('/like-comment', methods=["POST"])
def like_comment():
    data = request.get_json()
    dynamic_list[data["pidx"]]["comments"][data["cidx"]]["likes"] += 1
    save_data(DYNAMIC_FILE, dynamic_list)
    return "ok"


# ====================== 服务打分 ======================
@app.route('/rating')
def rating():
    total = len(rating_records)
    avg = round(sum(r["score"] for r in rating_records) / total, 1) if total > 0 else 0
    dist = [len([r for r in rating_records if r["score"] == i]) for i in range(1, 6)]
    maxd = max(dist) if dist else 1
    pct = [int(x / maxd * 100) for x in dist]
    return render_template_string('''
<!DOCTYPE html><html><head><meta charset="UTF-8"><title>服务打分</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}
:root{--gold:#C9A96E;--dark:#C41A1A;--bg:#FDFAF6;--border:#E8E0D5;}
body{font-family:"Noto Serif SC","STSong","Songti SC","Microsoft YaHei",sans-serif;background:var(--bg);padding:0;min-height:100vh;color:#3a3a3a;}
.box{background:#fff;padding:30px;border-radius:10px;text-align:center;max-width:460px;margin:20px auto;box-shadow:0 2px 16px rgba(0,0,0,0.04);border:1px solid var(--border);}
.star{font-size:46px;color:#ddd;cursor:pointer;transition:all 0.2s;}.star.active{color:var(--gold);}
button{padding:12px 32px;background:var(--dark);color:#fff;border:none;border-radius:4px;cursor:pointer;font-family:inherit;font-size:14px;letter-spacing:1.5px;transition:all 0.3s;}
button:hover{background:var(--gold);}
.stats{margin-top:20px;text-align:left;}.rating-item{display:flex;align-items:center;gap:10px;margin:10px 0;font-size:13px;}.bar{flex:1;height:28px;background:#f0ede5;border-radius:14px;overflow:hidden;}.bar-fill{height:100%;background:var(--gold);border-radius:14px;transition:width 0.6s;}</style>
</head><body>{{nav|safe}}<div class="box"><h2>⭐ 服务评价</h2><div><span class="star">★</span><span class="star">★</span><span class="star">★</span><span class="star">★</span><span class="star">★</span></div>
<button onclick="submit()">提交评价</button><div class="stats"><h3>评分统计</h3><div>平均分: {{avg}}/5.0（{{total}}人评价）</div>
<div class="rating-item"><div>5星</div><div class="bar"><div class="bar-fill" style="width:{{pct[4]}}%"></div></div><div>{{dist[4]}}人</div></div>
<div class="rating-item"><div>4星</div><div class="bar"><div class="bar-fill" style="width:{{pct[3]}}%"></div></div><div>{{dist[3]}}人</div></div>
<div class="rating-item"><div>3星</div><div class="bar"><div class="bar-fill" style="width:{{pct[2]}}%"></div></div><div>{{dist[2]}}人</div></div>
<div class="rating-item"><div>2星</div><div class="bar"><div class="bar-fill" style="width:{{pct[1]}}%"></div></div><div>{{dist[1]}}人</div></div>
<div class="rating-item"><div>1星</div><div class="bar"><div class="bar-fill" style="width:{{pct[0]}}%"></div></div><div>{{dist[0]}}人</div></div></div></div>
<script>let s=0;document.querySelectorAll('.star').forEach((st,i)=>{st.onclick=()=>{s=i+1;document.querySelectorAll('.star').forEach((x,j)=>{if(j<=i)x.classList.add('active');else x.classList.remove('active');})}});
async function submit(){if(!s){alert('请选择星级');return;}await fetch('/submit-rating',{method:'POST',body:JSON.stringify({score:s}),headers:{'Content-Type':'application/json'}});alert('评价成功！');location.reload();}{{footer|safe}}
</script></body>''',
                                  design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), avg=avg, total=total, dist=dist, pct=pct)


@app.route('/submit-rating', methods=["POST"])
def submit_rating():
    data = request.get_json()
    rating_records.append({"time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "score": data["score"]})
    save_data(RATING_FILE, rating_records)
    return jsonify({"code": 1})


# ====================== 用户系统 ======================
@app.route('/my')
def my_page():
    user = get_login_user()
    # 管理员访问 /my 重定向到管理后台
    if user == "admin":
        return redirect("/admin")
    if not user:
        return render_template_string('''
<!DOCTYPE html><html><head><meta charset="UTF-8"><title>登录 - 灵山胜境</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}
:root{--gold:#C9A96E;--dark:#C41A1A;--bg:#FDFAF6;--border:#E8E0D5;}
body{font-family:"Noto Serif SC","STSong","Songti SC","Microsoft YaHei",sans-serif;background:var(--bg);padding:0;min-height:100vh;color:#3a3a3a;}
.container{max-width:840px;margin:0 auto;padding:20px;}
.page-title{text-align:center;color:var(--dark);padding:40px 0 8px;font-size:26px;font-weight:400;letter-spacing:4px;}
.page-subtitle{text-align:center;color:var(--text-muted);margin-bottom:32px;font-size:13px;letter-spacing:1.5px;}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:20px;}
@media(max-width:600px){.grid2{grid-template-columns:1fr;}}
.login-box{background:#fff;border-radius:8px;padding:32px 28px;box-shadow:0 2px 20px rgba(0,0,0,0.05);text-align:center;border:1px solid var(--border);}
.login-box.tourist{border-top:3px solid var(--gold);}
.login-box.admin{border-top:3px solid var(--dark);}
.login-box .icon{font-size:36px;margin-bottom:8px;}
.login-box h2{color:var(--dark);margin-bottom:4px;font-size:18px;font-weight:400;letter-spacing:2px;}
.login-box .hint{color:var(--text-muted);font-size:11px;margin-bottom:18px;letter-spacing:1px;}
input{width:85%;padding:12px 16px;margin:7px 0;border-radius:4px;border:1px solid #d5d0c8;font-size:13px;outline:none;transition:0.2s;font-family:inherit;background:#fcfcf9;}
input:focus{border-color:var(--gold);box-shadow:0 0 0 3px rgba(212,168,83,0.08);}
.login-btn{width:85%;padding:12px;border:none;border-radius:4px;margin:10px 0;color:#fff;font-size:14px;letter-spacing:2px;cursor:pointer;transition:0.3s;font-family:inherit;}
.login-btn.tourist{background:var(--dark);}.login-btn.tourist:hover{background:var(--gold);}
.login-btn.admin{background:#333;}.login-btn.admin:hover{background:var(--gold);}
.reg-btn{background:transparent;border:1px solid #d5d0c8;color:#777;padding:10px;width:85%;border-radius:4px;cursor:pointer;font-size:12px;margin-top:4px;letter-spacing:1px;font-family:inherit;transition:0.2s;}
.reg-btn:hover{border-color:var(--gold);color:var(--gold);}
.admin-info{background:#faf8f2;border-radius:6px;padding:12px;margin-top:14px;font-size:11px;color:#8a7040;text-align:left;line-height:1.6;border:1px solid #e8e0cc;}
.admin-info strong{display:block;margin-bottom:3px;color:#6b4c20;}
</style>
</head><body>
{{nav|safe}}
<div class="container">
  <div class="page-title">灵 山 胜 境</div>
  <div class="page-subtitle">请选择您的登录方式</div>
  <div class="grid2">
    <!-- 游客登录 -->
    <div class="login-box tourist">
      <div class="icon">🧑‍💻</div>
      <h2>游客登录</h2>
      <div class="hint">注册账号或登录开始AI导览</div>
      <input id="acc" placeholder="👤 输入账号">
      <input id="pwd" type="password" placeholder="🔒 输入密码">
      <button class="login-btn tourist" id="loginBtn">🚀 游客登录</button>
      <button class="reg-btn" id="showRegBtn">📝 没有账号？点此注册</button>
      <div id="regBox" style="display:none;margin-top:10px;">
        <input id="regAcc" placeholder="设置新账号">
        <input id="regPwd" type="password" placeholder="设置密码">
        <button class="login-btn tourist" id="registerBtn">✅ 完成注册</button>
      </div>
    </div>
    <!-- 管理员登录 -->
    <div class="login-box admin">
      <div class="icon">🛡️</div>
      <h2>景区管理员</h2>
      <div class="hint">仅限景区工作人员</div>
      <input id="adminAcc" placeholder="👤 管理员账号" value="admin">
      <input id="adminPwd" type="password" placeholder="🔒 管理员密码">
      <button class="login-btn admin" id="adminLoginBtn">🔐 管理员登录</button>
      <div class="admin-info">
        <strong>💡 默认管理员账号：</strong>
        账号：admin<br>
        密码：123456<br>
        <span style="color:var(--text-muted);">登录后可管理景区数据、用户、公告等</span>
      </div>
    </div>
  </div>
</div>
<script>
function showReg(){document.getElementById('regBox').style.display='block';}
async function login(){
  let a=document.getElementById('acc').value.trim(),p=document.getElementById('pwd').value.trim();
  if(!a||!p){alert('请输入账号和密码');return;}
  let r=await fetch('/do-login',{method:'POST',body:JSON.stringify({acc:a,pwd:p}),headers:{'Content-Type':'application/json'}});
  let d=await r.json();
  if(d.code===1){alert('登录成功！');location.reload();}else{alert('账号或密码错误');}
}
async function adminLogin(){
  let a=document.getElementById('adminAcc').value.trim(),p=document.getElementById('adminPwd').value.trim();
  if(!p){alert('请输入管理员密码');return;}
  let r=await fetch('/do-login',{method:'POST',body:JSON.stringify({acc:a,pwd:p}),headers:{'Content-Type':'application/json'}});
  let d=await r.json();
  if(d.code===1){alert('管理员登录成功！');location.href='/admin';}else{alert('管理员账号或密码错误');}
}
async function register(){
  let a=document.getElementById('regAcc').value.trim(),p=document.getElementById('regPwd').value.trim();
  if(!a||!p){alert('请输入账号和密码');return;}
  let r=await fetch('/do-reg',{method:'POST',body:JSON.stringify({acc:a,pwd:p}),headers:{'Content-Type':'application/json'}});
  let d=await r.json();
  if(d.code===1){alert('注册成功，请登录');location.reload();}else{alert('账号已存在，请换一个');}
}
window.showReg=showReg;window.login=login;window.adminLogin=adminLogin;window.register=register;
document.addEventListener('DOMContentLoaded',function(){
  var map=[['loginBtn',login],['showRegBtn',showReg],['registerBtn',register],['adminLoginBtn',adminLogin]];
  map.forEach(function(item){var el=document.getElementById(item[0]);if(el)el.addEventListener('click',function(e){e.preventDefault();item[1]();});});
  ['pwd','adminPwd'].forEach(function(id){var el=document.getElementById(id);if(el)el.addEventListener('keydown',function(e){if(e.key==='Enter'){e.preventDefault();id==='adminPwd'?adminLogin():login();}});});
});
</script>
{{footer|safe}}
</body>''',
                                      design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer())
    info = account_list.get(user)
    if not info: session.clear(); return redirect("/my")
    my_dynamic = [x for x in dynamic_list if x["uid"] == user]
    my_orders = sorted([x for x in ticket_orders if x.get("uid") == user], key=lambda x: x.get("time", ""), reverse=True)
    return render_template_string('''
<!DOCTYPE html><html><head><meta charset="UTF-8"><title>我的主页</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}
body{background:#e8f4f8;margin:0;}.top-bar{background:var(--red-primary);color:#fff;padding:30px;text-align:center;}
.avatar{width:80px;height:80px;border-radius:50%;background:var(--gold-primary);margin:0 auto;line-height:80px;font-size:28px;color:var(--red-primary);}
.opt-box{text-align:center;margin:15px;}.opt-box button{margin:0 8px;padding:8px 18px;border-radius:25px;border:1px solid #2c5f8a;background:#fff;color:var(--red-primary);cursor:pointer;}
.info-card{max-width:500px;margin:20px auto;background:#fff;padding:25px;border-radius:20px;}
.info-card input{width:70%;padding:8px;border-radius:20px;border:1px solid var(--warm-border);margin:5px 0;}
.avatar-select span{display:inline-block;width:40px;height:40px;line-height:40px;text-align:center;border-radius:50%;background:#e8f0fe;margin:5px;cursor:pointer;}
.avatar-select span.active{border:2px solid #2c5f8a;background:#d0e5f5;}
.work-card{max-width:680px;margin:20px auto;}.work-item{padding:15px;background:#fff;border-radius:15px;margin:10px 0;border:1px solid var(--warm-border);}
.order-item{display:grid;grid-template-columns:1fr auto;gap:10px;align-items:center;}
.order-meta{font-size:12px;color:var(--text-muted);margin-top:6px;line-height:1.8;}
.order-status{display:inline-block;padding:4px 10px;border-radius:999px;background:#fff7e6;color:#9a6500;border:1px solid #f2d59a;font-size:12px;white-space:nowrap;}
.order-amount{color:var(--red-primary);font-size:18px;font-weight:bold;}</style>
</head><body>{{nav|safe}}<div class="top-bar"><div class="avatar">{{info.avatar}}</div><h2>{{info.name}}</h2><div class="opt-box"><button onclick="editInfo()">编辑资料</button><button onclick="location.href='/logout'">切换账号</button><button onclick="location.href='/do-logout'">退出登录</button></div></div>
<div class="info-card" id="editBox" style="display:none;"><h3>编辑资料</h3>昵称：<input id="nick" value="{{info.name}}"><br>电话：<input id="phone" value="{{info.phone}}"><br>头像：<div class="avatar-select">{% for a in avatar_list %}<span class="{{'active' if a==info.avatar else ''}}" onclick="selAvatar('{{a}}')">{{a}}</span>{% endfor %}</div><button onclick="saveInfo()">保存</button></div>
<div class="work-card"><h3>我的门票订单</h3>{% for item in my_orders %}<div class="work-item order-item"><div><strong>{{item.ticket_name}} × {{item.quantity}}</strong><div class="order-meta">订单号：{{item.id}} · 入园日期：{{item.visit_date}}<br>联系人：{{item.visitor_name}} {{item.phone}} · 下单时间：{{item.time}}</div></div><div style="text-align:right;"><span class="order-status">{{item.status}}</span><div class="order-amount">¥{{item.amount}}</div></div></div>{% else %}<div style="text-align:center;color:var(--text-muted);background:#fff;border:1px dashed var(--warm-border);border-radius:14px;padding:22px;">暂无门票订单，前往 <a href="/services" style="color:var(--red-primary);">景区服务</a> 预约门票</div>{% endfor %}</div>
<div class="work-card"><h3>我的动态</h3>{% for item in my_dynamic %}<div class="work-item">{{item.content}}<div style="font-size:12px;color:var(--text-muted);margin-top:5px;">{{item.time}}</div></div>{% else %}<div style="text-align:center;color:var(--text-muted);">暂无动态</div>{% endfor %}</div>
<script>let nowAvatar="{{info.avatar}}";function editInfo(){document.getElementById('editBox').style.display='block';}
function selAvatar(a){nowAvatar=a;document.querySelectorAll('.avatar-select span').forEach(el=>el.classList.remove('active'));event.target.classList.add('active');}
async function saveInfo(){let nick=document.getElementById('nick').value,phone=document.getElementById('phone').value;await fetch('/save-my-info',{method:'POST',body:JSON.stringify({nick:nick,phone:phone,avatar:nowAvatar}),headers:{'Content-Type':'application/json'}});alert('保存成功');location.reload();}
</script>{{footer|safe}}</body>''',
                                  design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), info=info, avatar_list=avatar_list, my_dynamic=my_dynamic, my_orders=my_orders)


@app.route('/do-login', methods=["POST"])
def do_login():
    data = request.get_json()
    acc, pwd = data.get("acc", "").strip(), data.get("pwd", "").strip()
    if acc in account_list and account_list[acc]["pwd"] == pwd:
        session["login_user"] = acc
        return jsonify({"code": 1})
    return jsonify({"code": 0})


@app.route('/do-reg', methods=["POST"])
def do_reg():
    data = request.get_json()
    acc, pwd = data.get("acc", "").strip(), data.get("pwd", "").strip()
    if acc in account_list: return jsonify({"code": 0})
    account_list[acc] = {"pwd": pwd, "avatar": "1", "name": acc, "phone": ""}
    save_data(ACCOUNT_FILE, account_list)
    return jsonify({"code": 1})


@app.route('/do-logout')
def do_logout():
    session.clear()
    return redirect("/my")


@app.route('/logout')
def logout_redirect():
    return redirect("/do-logout")


@app.route('/save-my-info', methods=["POST"])
def save_my_info():
    user = get_login_user()
    if not user: return jsonify({"code": 0})
    data = request.get_json()
    account_list[user]["name"] = data.get("nick", user)
    account_list[user]["phone"] = data.get("phone", "")
    account_list[user]["avatar"] = data.get("avatar", "1")
    save_data(ACCOUNT_FILE, account_list)
    return jsonify({"code": 1})


@app.route('/api/ticket-order/create', methods=["POST"])
def api_create_ticket_order():
    user = get_login_user()
    if not user or user == "admin":
        return jsonify({"code": 401, "msg": "请先使用游客账号登录后再预约门票"})
    data = request.get_json() or {}
    ticket_type = data.get("ticket_type", "adult")
    product = TICKET_PRODUCTS.get(ticket_type)
    if not product:
        return jsonify({"code": 0, "msg": "请选择有效票种"})
    visit_date = str(data.get("visit_date", "")).strip()
    visitor_name = str(data.get("visitor_name", "")).strip()
    phone = str(data.get("phone", "")).strip()
    remark = str(data.get("remark", "")).strip()
    try:
        quantity = int(data.get("quantity", 1))
    except Exception:
        quantity = 1
    if not visit_date:
        return jsonify({"code": 0, "msg": "请选择入园日期"})
    if not visitor_name or not phone:
        return jsonify({"code": 0, "msg": "请填写联系人和手机号"})
    if quantity < 1 or quantity > 20:
        return jsonify({"code": 0, "msg": "单次预约数量需在1-20张之间"})
    order = {
        "id": "LS" + datetime.datetime.now().strftime("%Y%m%d%H%M%S") + uuid.uuid4().hex[:4].upper(),
        "uid": user,
        "user_name": account_list.get(user, {}).get("name", user),
        "ticket_type": ticket_type,
        "ticket_name": product["name"],
        "unit_price": product["price"],
        "quantity": quantity,
        "amount": product["price"] * quantity,
        "visit_date": visit_date,
        "visitor_name": visitor_name,
        "phone": phone,
        "remark": remark,
        "status": "待确认",
        "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    ticket_orders.append(order)
    save_data(TICKET_ORDERS_FILE, ticket_orders)
    return jsonify({"code": 1, "msg": "预约提交成功", "order": order})


@app.route('/user/<uid>')
def user_profile(uid):
    if uid not in account_list: return "用户不存在"
    info = account_list[uid]
    user_dynamic = [x for x in dynamic_list if x["uid"] == uid]
    return render_template_string('''
<!DOCTYPE html><html><head><meta charset="UTF-8"><title>{{uid}}的主页</title><style>
body{background:#e8f4f8;margin:0;}.top-bar{background:var(--red-primary);color:#fff;padding:30px;text-align:center;}
.avatar{width:80px;height:80px;border-radius:50%;background:var(--gold-primary);margin:0 auto;line-height:80px;font-size:28px;color:var(--red-primary);}
.work-card{max-width:500px;margin:20px auto;}.work-item{padding:15px;background:#fff;border-radius:15px;margin:10px 0;}</style>
</head><body>{{nav|safe}}<div class="top-bar"><div class="avatar">{{info.avatar}}</div><h2>{{info.name}}</h2></div>
<div class="work-card"><h3>{{uid}}的动态</h3>{% for item in user_dynamic %}<div class="work-item">{{item.content}}<div style="font-size:12px;color:var(--text-muted);">{{item.time}}</div></div>{% endfor %}<div style="text-align:center;"><a href="/dynamic" style="display:inline-block;margin-top:20px;padding:10px 25px;background:var(--red-primary);color:#fff;border-radius:30px;text-decoration:none;">← 返回动态广场</a></div></div></body>''',
                                  design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), uid=uid, info=info, user_dynamic=user_dynamic)


# ====================== 管理后台 ======================
@cached(ttl_seconds=30)
def _compute_admin_stats():
    """统一计算管理后台所需的全部统计数据（仅遍历一次chat_records）"""
    now = datetime.datetime.now()
    today_str = now.strftime("%m-%d")
    week_ago_str = (now - datetime.timedelta(days=7)).strftime("%m-%d")

    # 初始化累加器
    today_chat = 0
    week_chat = 0
    daily = {}  # 近7天每日
    q_counter = Counter()
    hour_counter = Counter()

    for i in range(6, -1, -1):
        d = (now - datetime.timedelta(days=i)).strftime("%m-%d")
        daily[d] = 0

    for rec in chat_records:
        t = rec.get("time", "")
        q = rec.get("q", "")
        # 今日
        if today_str in t:
            today_chat += 1
        # 本周
        if t >= week_ago_str:
            week_chat += 1
        # 每日统计
        for dk in daily:
            if dk in t:
                daily[dk] += 1
        # 热门问题
        if q:
            q_counter[q] += 1
        # 活跃时段
        if len(t) >= 5:
            h = t[-5:-3]
            if h.isdigit():
                hour_counter[h] += 1

    # 评分统计
    total_rating = len(rating_records)
    avg_rating = round(sum(r["score"] for r in rating_records) / total_rating, 1) if total_rating > 0 else 0
    score_dist = [len([r for r in rating_records if r["score"] == i]) for i in range(1, 6)]

    return {
        "today_chat": today_chat,
        "week_chat": week_chat,
        "total_chat": len(chat_records),
        "total_rating": total_rating,
        "avg_rating": avg_rating,
        "score_dist": score_dist,
        "daily_keys": list(daily.keys()),
        "daily_vals": list(daily.values()),
        "top_qs": q_counter.most_common(5),
        "dynamic_cnt": len(dynamic_list),
        "order_cnt": len(ticket_orders),
        "kb_cnt": len(LINGSHAN_KB),
        "now_time": now.strftime("%Y-%m-%d %H:%M:%S"),
    }


@app.route('/admin')
@require_admin
def admin_dashboard():
    """管理后台数据大屏"""
    stats = _compute_admin_stats()
    return render_template_string('''
<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width"><title>管理后台</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}
body{background:var(--warm-white);padding:20px;font-family:"Microsoft YaHei",sans-serif}
.header{background:linear-gradient(135deg,var(--red-deep),var(--red-primary));color:#fff;padding:30px;border-radius:20px;margin-bottom:25px;text-align:center}
.header h1{margin-bottom:8px}
.header p{opacity:0.8}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:20px;max-width:1200px;margin:0 auto 25px}
.card{background:#fff;padding:22px;border-radius:18px;text-align:center;box-shadow:0 2px 10px rgba(0,0,0,0.05);transition:transform 0.2s}
.card:hover{transform:translateY(-3px)}
.card .num{font-size:36px;color:var(--red-primary);font-weight:bold}
.card .label{font-size:13px;color:var(--text-muted);margin-top:6px}
.card .trend{font-size:12px;margin-top:4px}
.trend.up{color:#4caf50}.trend.down{color:#e74c3c}
.panel{background:#fff;border-radius:18px;padding:20px;box-shadow:0 2px 10px rgba(0,0,0,0.05);margin-bottom:20px}
.panel h3{color:var(--red-primary);margin-bottom:15px;font-size:16px}
.chart{width:100%;height:300px}
.top-qs{list-style:none;padding:0}
.top-qs li{padding:10px 15px;margin:6px 0;background:var(--red-bg);border-radius:12px;display:flex;justify-content:space-between}
.top-qs .rank{color:var(--red-primary);font-weight:bold}
</style></head><body>{{nav|safe}}
<div class="header"><h1>🏔️ 灵山胜境 AI智慧导游 · 管理平台</h1><p>{{stats.now_time}} · 系统运行中</p></div>
<div class="grid" style="max-width:1200px">
  <div class="card"><div class="num">{{stats.today_chat}}</div><div class="label">今日对话</div><div class="trend up">实时统计</div></div>
  <div class="card"><div class="num">{{stats.week_chat}}</div><div class="label">本周对话</div><div class="trend up">近7天</div></div>
  <div class="card"><div class="num">{{stats.total_chat}}</div><div class="label">累计服务</div><div class="trend">总人次</div></div>
  <div class="card"><div class="num">{{stats.avg_rating}}<small style="font-size:16px">/5</small></div><div class="label">综合评分</div><div class="trend up">{{stats.total_rating}}人评价</div></div>
  <div class="card"><div class="num">{{stats.dynamic_cnt}}</div><div class="label">游客动态</div><div class="trend">帖子数</div></div>
  <div class="card"><div class="num">{{stats.order_cnt}}</div><div class="label">门票订单</div><div class="trend">预约同步</div></div>
  <div class="card"><div class="num">{{stats.kb_cnt}}</div><div class="label">知识条目</div><div class="trend">条</div></div>
</div>
<div style="max-width:1200px;margin:0 auto;display:grid;grid-template-columns:1fr 1fr;gap:20px">
  <div class="panel">
    <h3>📈 近7天对话趋势</h3>
    <div class="chart" id="trendChart"></div>
  </div>
  <div class="panel">
    <h3>⭐ 评分分布</h3>
    <div class="chart" id="scoreChart"></div>
  </div>
</div>
<div style="max-width:1200px;margin:20px auto">
  <div class="panel">
    <h3>🔥 热门问题 TOP5</h3>
    <ul class="top-qs">
      {% for q, cnt in stats.top_qs %}
      <li><span class="rank">#{{loop.index}}</span><span>{{q[:50]}}</span><span style="color:#999">{{cnt}}次</span></li>
      {% endfor %}
    </ul>
  </div>
</div>
<!-- ECharts 移至底部异步加载，不再阻塞页面渲染 -->
<script defer src="https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js"></script>
<script>
// 页面内容会立刻显示，图表在ECharts加载完成后才初始化
function initCharts() {
    if(!window.echarts){renderAdminFallback();return;}
    var trendChart = echarts.init(document.getElementById('trendChart'));
    trendChart.setOption({
      tooltip:{trigger:'axis'},
      xAxis:{type:'category',data:{{stats.daily_keys|tojson}}},
      yAxis:{type:'value',name:'对话次数'},
      series:[{data:{{stats.daily_vals|tojson}},type:'line',smooth:true,areaStyle:{color:'rgba(44,95,138,0.15)'},lineStyle:{color:'#2c5f8a'},itemStyle:{color:'#2c5f8a'}}],
      grid:{left:40,right:20,top:10,bottom:30}
    });
    var scoreChart = echarts.init(document.getElementById('scoreChart'));
    scoreChart.setOption({
      tooltip:{trigger:'axis'},
      xAxis:{type:'category',data:['1星','2星','3星','4星','5星']},
      yAxis:{type:'value',name:'评价人数'},
      series:[{data:{{stats.score_dist|tojson}},type:'bar',itemStyle:{color:function(p){return["#e74c3c","#e67e22","#f1c40f","#2ecc71","#27ae60"][p.dataIndex]}},barWidth:'50%'}],
      grid:{left:40,right:20,top:10,bottom:30}
    });
    window.addEventListener('resize',function(){trendChart.resize();scoreChart.resize()});
}
function bootAdminDashboard(){
    if(window.echarts){initCharts();}
    else if((window.__adminWait=(window.__adminWait||0)+1)<20){setTimeout(bootAdminDashboard,120);}
    else{renderAdminFallback();}
}
function renderAdminFallback(){
    document.getElementById('trendChart').innerHTML='<div style="height:100%;display:flex;align-items:center;justify-content:center;color:#777;background:#faf8f2;border:1px dashed #e8e0d5;border-radius:12px">图表库加载较慢，核心统计卡片已正常显示</div>';
    document.getElementById('scoreChart').innerHTML='<div style="height:100%;display:flex;align-items:center;justify-content:center;color:#777;background:#faf8f2;border:1px dashed #e8e0d5;border-radius:12px">评分分布：{{stats.score_dist|tojson}}</div>';
}
bootAdminDashboard();
</script>
{{footer|safe}}
</body></html>''',
        design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), stats=stats)


# ====================== 知识库管理API ======================
@app.route('/admin/knowledge')
@require_admin
def admin_knowledge():
    """知识库管理页面"""
    return render_template_string('''
<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width"><title>知识库管理</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}
{{admin_css|safe}}
body{background:var(--warm-white);font-family:"Microsoft YaHei",sans-serif}
.container{max-width:1220px;margin:0 auto}
.toolbar{display:flex;gap:10px;margin-bottom:18px;flex-wrap:wrap;padding:14px}
.toolbar button,.toolbar input{padding:10px 14px;border-radius:8px;border:1px solid var(--warm-border);font-size:14px;cursor:pointer}
.toolbar button{background:var(--red-primary);color:#fff;border:none}
.toolbar button.danger{background:#e74c3c}
.toolbar input{flex:1;min-width:200px;background:#fff}
.entry-card{background:#fff;border:1px solid var(--warm-border);border-radius:10px;padding:16px;margin-bottom:10px;box-shadow:0 3px 12px rgba(44,28,10,.04);display:flex;gap:15px;align-items:flex-start}
.entry-card .key{font-weight:bold;color:var(--red-primary);min-width:120px;font-size:15px}
.entry-card .value{flex:1;color:#555;line-height:1.6;font-size:14px}
.entry-card .actions{display:flex;gap:8px}
.entry-card .actions button{padding:6px 12px;border-radius:6px;border:1px solid #ddd;cursor:pointer;font-size:12px;background:#fff}
.entry-card .actions .edit-btn{color:var(--red-primary);border-color:#2c5f8a}
.entry-card .actions .del-btn{color:#e74c3c;border-color:#e74c3c}
.modal{display:none;position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.5);z-index:2000;justify-content:center;align-items:center}
.modal.active{display:flex}
.modal-content{background:#fff;border-radius:10px;padding:26px;width:90%;max-width:640px;border:1px solid var(--warm-border)}
.modal-content h3{margin-bottom:20px;color:var(--red-deep)}
.modal-content input,.modal-content textarea{width:100%;padding:12px;border-radius:12px;border:1px solid var(--warm-border);margin-bottom:12px;font-size:14px}
.modal-content textarea{height:150px;resize:vertical}
.modal-content textarea.import-json{height:220px;font-family:Consolas,"Courier New",monospace;font-size:13px}
.modal-content button{padding:10px 20px;border-radius:8px;border:none;cursor:pointer;font-size:14px;margin-right:8px}
.modal-content .save-btn{background:var(--red-primary);color:#fff}
.modal-content .cancel-btn{background:#eee;color:#333}
.hint{font-size:12px;color:#777;line-height:1.8;margin:-4px 0 12px}
.import-actions{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:10px}
.stats{display:flex;gap:15px;margin-bottom:18px}
.stat-card{background:#fff;border:1px solid var(--warm-border);padding:18px 24px;border-radius:10px;box-shadow:0 3px 12px rgba(44,28,10,.04);text-align:center;flex:1}
.stat-card .num{font-size:32px;color:var(--red-primary);font-weight:bold}
.stat-card .label{font-size:13px;color:var(--text-muted);margin-top:4px}
@media(max-width:700px){.entry-card{display:block}.entry-card .actions{margin-top:12px}.stats{display:block}.stat-card{margin-bottom:10px}}
</style></head><body>
{{nav|safe}}
<main class="admin-page">
<div class="admin-hero"><div><h2>知识库管理</h2><p>维护数字人问答知识，直接影响游客咨询准确率与导览体验。</p></div><a href="/admin">返回总览</a></div>
<div class="container">
<div class="stats">
  <div class="stat-card"><div class="num" id="totalCount">-</div><div class="label">知识条目总数</div></div>
  <div class="stat-card"><div class="num" id="totalLen">-</div><div class="label">总字数</div></div>
</div>
<div class="toolbar admin-card">
  <input type="text" id="searchInput" placeholder="🔍 搜索知识条目..." oninput="renderList()">
  <button onclick="showAddModal()">+ 新增条目</button>
  <button onclick="exportKB()">📥 导出</button>
  <button class="danger" onclick="importKB()">📤 导入</button>
</div>
<div id="entryList"></div>
</div>
</main>
<div class="modal" id="editModal">
  <div class="modal-content">
    <h3 id="modalTitle">编辑知识条目</h3>
    <input type="text" id="editKey" placeholder="条目名称（如：灵山大佛）">
    <textarea id="editValue" placeholder="条目内容..."></textarea>
    <button class="save-btn" onclick="saveEntry()">保存</button>
    <button class="cancel-btn" onclick="closeModal()">取消</button>
  </div>
</div>
<div class="modal" id="importModal">
  <div class="modal-content">
    <h3>导入知识库</h3>
    <div class="hint">支持 JSON 文件或直接粘贴 JSON。可用格式：{"标题":"内容"}、{"data":{"标题":"内容"}}、[{"key":"标题","value":"内容"}]。</div>
    <div class="import-actions">
      <button class="cancel-btn" onclick="chooseImportFile()">选择 JSON 文件</button>
      <span id="importFileName" class="hint"></span>
    </div>
    <input type="file" id="importFile" accept=".json,application/json" style="display:none" onchange="loadImportFile(this)">
    <textarea id="importJsonText" class="import-json" placeholder='例如：&#10;{&#10;  "灵山大佛": "灵山大佛通高88米，是世界最高露天青铜释迦牟尼立像。"&#10;}'></textarea>
    <button class="save-btn" onclick="submitImport()">确认导入</button>
    <button class="cancel-btn" onclick="closeImportModal()">取消</button>
  </div>
</div>
<script>
let kbData = {};
let editingKey = null;
fetch('/api/knowledge').then(r=>r.json()).then(d=>{kbData=d.data||{};renderList();updateStats()});
function updateStats(){
  let keys=Object.keys(kbData),total=keys.reduce((s,k)=>s+(kbData[k]||'').length,0);
  document.getElementById('totalCount').textContent=keys.length;
  document.getElementById('totalLen').textContent=total;
}
function renderList(){
  let q=(document.getElementById('searchInput').value||'').toLowerCase();
  let html='';
  Object.entries(kbData).filter(([k])=>!q||k.toLowerCase().includes(q)||(kbData[k]||'').toLowerCase().includes(q))
    .forEach(([k,v])=>{html+=`<div class="entry-card"><div class="key">${esc(k)}</div><div class="value">${esc(v).substring(0,200)}${v.length>200?'...':''}</div><div class="actions"><button class="edit-btn" onclick="editEntry('${esc(k)}')">编辑</button><button class="del-btn" onclick="delEntry('${esc(k)}')">删除</button></div></div>`});
  document.getElementById('entryList').innerHTML=html||'<div style="text-align:center;color:var(--text-muted);padding:40px">暂无匹配条目</div>';
}
function esc(s){return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;')}
function showAddModal(){editingKey=null;document.getElementById('modalTitle').textContent='新增知识条目';document.getElementById('editKey').value='';document.getElementById('editValue').value='';document.getElementById('editModal').classList.add('active')}
function editEntry(k){editingKey=k;document.getElementById('modalTitle').textContent='编辑: '+k;document.getElementById('editKey').value=k;document.getElementById('editKey').disabled=true;document.getElementById('editValue').value=kbData[k]||'';document.getElementById('editModal').classList.add('active')}
function closeModal(){document.getElementById('editModal').classList.remove('active');editingKey=null;document.getElementById('editKey').disabled=false}
async function saveEntry(){
  let k=document.getElementById('editKey').value.trim(),v=document.getElementById('editValue').value.trim();
  if(!k||!v)return alert('名称和内容不能为空');
  await fetch('/api/knowledge/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({key:k,value:v,old_key:editingKey})});
  let r=await fetch('/api/knowledge');kbData=(await r.json()).data||{};closeModal();renderList();updateStats();
}
async function delEntry(k){if(!confirm('确定删除 "'+k+'" 吗？'))return;await fetch('/api/knowledge/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({key:k})});let r=await fetch('/api/knowledge');kbData=(await r.json()).data||{};renderList();updateStats()}
function exportKB(){let b=new Blob([JSON.stringify(kbData, null, 2)],{type:'application/json'});let a=document.createElement('a');a.href=URL.createObjectURL(b);a.download='lingshan_knowledge_backup.json';a.click()}
function importKB(){
  closeModal();
  document.getElementById('importFile').value='';
  document.getElementById('importFileName').textContent='';
  document.getElementById('importJsonText').value='';
  document.getElementById('importModal').classList.add('active');
}
function closeImportModal(){document.getElementById('importModal').classList.remove('active')}
function chooseImportFile(){document.getElementById('importFile').click()}
async function loadImportFile(f){
  let file=f.files[0];if(!file)return;
  document.getElementById('importFileName').textContent=file.name;
  document.getElementById('importJsonText').value=await file.text();
}
async function submitImport(){
  let t=document.getElementById('importJsonText').value.trim();
  if(!t)return alert('请先选择 JSON 文件或粘贴 JSON 内容');
  try{
    let d=JSON.parse(t);
    let res=await fetch('/api/knowledge/import',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(d)});
    let out=await res.json();
    if(out.code!==1) return alert('导入失败: '+(out.msg||'格式不支持'));
    let r=await fetch('/api/knowledge');kbData=(await r.json()).data||{};closeImportModal();renderList();updateStats();
    alert(out.msg||'导入成功!');
  }catch(e){alert('导入失败: JSON格式错误，请检查逗号、引号和括号是否完整')}
}
</script></body></html>''',
        design_css=get_design_system_css(), nav=get_nav_bar(), admin_css=get_admin_page_css())

@app.route('/api/knowledge')
def api_knowledge_list():
    return jsonify({"data": LINGSHAN_KB, "total": len(LINGSHAN_KB)})

@app.route('/api/knowledge/save', methods=['POST'])
def api_knowledge_save():
    data = request.get_json()
    key = data.get('key', '').strip()
    value = data.get('value', '').strip()
    old_key = data.get('old_key', '').strip()
    if not key or not value:
        return jsonify({"code": 0, "msg": "参数不完整"})
    if old_key and old_key in LINGSHAN_KB:
        del LINGSHAN_KB[old_key]
    LINGSHAN_KB[key] = value
    save_data(KNOWLEDGE_FILE, LINGSHAN_KB)
    return jsonify({"code": 1, "msg": "保存成功"})

@app.route('/api/knowledge/delete', methods=['POST'])
def api_knowledge_delete():
    data = request.get_json()
    key = data.get('key', '').strip()
    if key in LINGSHAN_KB:
        del LINGSHAN_KB[key]
        save_data(KNOWLEDGE_FILE, LINGSHAN_KB)
    return jsonify({"code": 1, "msg": "删除成功"})


def extract_knowledge_entries(data):
    """Normalize common knowledge-base JSON shapes into {title: content}."""
    if isinstance(data, dict):
        for wrapper_key in ("data", "knowledge", "kb", "items", "entries", "list"):
            wrapped = data.get(wrapper_key)
            if isinstance(wrapped, (dict, list)):
                return extract_knowledge_entries(wrapped)

        entries = {}
        for key, value in data.items():
            if key in {"total", "code", "msg", "message"}:
                continue
            if isinstance(value, str) and value.strip():
                entries[str(key).strip()] = value.strip()
            elif isinstance(value, dict):
                title = value.get("key") or value.get("title") or value.get("name") or value.get("question") or key
                content = value.get("value") or value.get("content") or value.get("answer") or value.get("text")
                if title and isinstance(content, str) and content.strip():
                    entries[str(title).strip()] = content.strip()
        return entries

    if isinstance(data, list):
        entries = {}
        for item in data:
            if not isinstance(item, dict):
                continue
            title = item.get("key") or item.get("title") or item.get("name") or item.get("question") or item.get("q")
            content = item.get("value") or item.get("content") or item.get("answer") or item.get("a") or item.get("text")
            if title and isinstance(content, str) and content.strip():
                entries[str(title).strip()] = content.strip()
        return entries

    return {}


@app.route('/api/knowledge/import', methods=['POST'])
def api_knowledge_import():
    data = request.get_json()
    entries = extract_knowledge_entries(data)
    if not entries:
        return jsonify({"code": 0, "msg": "没有识别到可导入的知识条目。支持 {'标题':'内容'}、{'data':{...}} 或 [{'key':'标题','value':'内容'}] 格式"})
    imported = 0
    for key, value in entries.items():
        key = str(key).strip()
        value = str(value).strip()
        if key and value:
            LINGSHAN_KB[key] = value
            imported += 1
    if imported <= 0:
        return jsonify({"code": 0, "msg": "导入内容为空"})
    save_data(KNOWLEDGE_FILE, LINGSHAN_KB)
    return jsonify({"code": 1, "msg": f"导入成功：{imported} 条", "imported": imported})

# ====================== 游客感受度报告 ======================
@app.route('/admin/report')
@require_admin
@cached(ttl_seconds=30)
def admin_report():
    """游客感受度报告（数据计算已缓存30秒）"""
    # 关键词分析（单次join + 单次遍历）
    all_questions = ' '.join([x.get('q', '') for x in chat_records])
    keywords = ['门票','大佛','路线','梵宫','九龙','历史','祈福','美食','交通','开放','拍照','素斋','祥符','五印','游玩']
    keyword_counts = {k: all_questions.count(k) for k in keywords}
    top_keywords = sorted(keyword_counts.items(), key=lambda x: x[1], reverse=True)[:8]

    # 近7天评分趋势（合并遍历rating_records）
    now = datetime.datetime.now()
    ratings_7d = []
    for i in range(6, -1, -1):
        d = (now - datetime.timedelta(days=i)).strftime("%m-%d")
        day_ratings = [r for r in rating_records if d in r.get('time', '')]
        if day_ratings:
            ratings_7d.append(round(sum(r['score'] for r in day_ratings)/len(day_ratings), 2))
        else:
            ratings_7d.append(0)

    # 时段分析 + 热门问题（chat_records单次遍历）
    hour_dist = Counter()
    q_counter = Counter()
    for x in chat_records:
        t = x.get('time', '')
        if t and len(t) >= 5:
            h = t[-5:-3]
            if h.isdigit():
                hour_dist[h] += 1
        q = x.get('q', '')
        if q:
            q_counter[q] += 1
    hour_keys = sorted(hour_dist.keys())

    # 服务建议
    suggestions = []
    total_rating = len(rating_records)
    avg_rating = round(sum(r['score'] for r in rating_records)/total_rating, 1) if total_rating > 0 else 0
    if total_rating > 0:
        if avg_rating < 3.5: suggestions.append("⚠️ 整体满意度偏低，建议优化AI回答质量")
        if avg_rating >= 4: suggestions.append("✅ 游客满意度良好，继续保持服务质量")
    lack_kb = [k for k, v in LINGSHAN_KB.items() if len(v) < 30]
    if lack_kb: suggestions.append(f"📝 知识库中{len(lack_kb)}个条目内容偏短，建议补充详细信息")
    top_q = q_counter.most_common(3)
    if top_q: suggestions.append(f"💡 高频问题TOP3：{'、'.join([q[0][:15] for q in top_q])}，建议在知识库中重点完善")
    if len(chat_records) < 50: suggestions.append("📊 交互数据量较少，建议收集更多游客反馈以优化模型")

    date_labels = [(now - datetime.timedelta(days=i)).strftime("%m-%d") for i in range(6, -1, -1)]
    max_cnt = max([c for _, c in top_keywords]) if top_keywords else 1

    return render_template_string('''
<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width"><title>游客感受度报告</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}
{{admin_css|safe}}
body{background:var(--warm-white);font-family:"Microsoft YaHei",sans-serif}
.container{max-width:1220px;margin:0 auto}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:20px;margin-bottom:20px}
@media(max-width:768px){.grid2{grid-template-columns:1fr}}
.panel{background:#fff;border:1px solid var(--warm-border);border-radius:10px;padding:20px;box-shadow:0 3px 12px rgba(44,28,10,.04)}
.panel h3{color:var(--red-primary);margin-bottom:12px;font-size:15px}
.chart{width:100%;height:280px}
.suggestions{list-style:none;padding:0}
.suggestions li{padding:12px 15px;margin:8px 0;background:var(--warm-light);border-radius:8px;border-left:3px solid var(--gold-primary);font-size:14px;line-height:1.6}
.kw-bar{display:grid;grid-template-columns:60px minmax(0,1fr) 44px;align-items:center;gap:10px;margin:8px 0}
.kw-label{font-size:13px;font-weight:bold;color:var(--red-primary)}
.kw-track{height:22px;background:rgba(153,136,110,.16);border-radius:999px;overflow:hidden}
.kw-fill{height:100%;background:linear-gradient(90deg,var(--red-primary),var(--gold-primary));border-radius:999px;transition:width 0.5s}
.kw-count{text-align:right;font-size:12px;color:#999}
</style></head><body>
{{nav|safe}}
<main class="admin-page">
<div class="container">
<div class="admin-hero"><div><h2>游客感受度分析报告</h2><p>汇总游客问答、评分与活跃时段，辅助景区优化知识库与服务策略。</p></div><a href="/admin">返回总览</a></div>
<div class="grid2">
  <div class="panel">
    <h3>🔍 游客关注点分析</h3>
    {% for kw, cnt in top_keywords %}
    <div class="kw-bar"><span class="kw-label">{{kw}}</span><div class="kw-track"><div class="kw-fill" style="width:{{((cnt/max_cnt)*100)|round(1) if max_cnt>0 else 0}}%"></div></div><span class="kw-count">{{cnt}}次</span></div>
    {% endfor %}
  </div>
  <div class="panel">
    <h3>📊 近7天满意度趋势</h3>
    <div class="chart" id="sentimentChart"></div>
  </div>
</div>
<div class="grid2">
  <div class="panel">
    <h3>⏰ 游客活跃时段分布</h3>
    <div class="chart" id="hourChart"></div>
  </div>
  <div class="panel">
    <h3>💡 智能服务建议</h3>
    <ul class="suggestions">
      {% for s in suggestions %}
      <li>{{s}}</li>
      {% endfor %}
      {% if not suggestions %}
      <li>✅ 系统运行正常，暂无特别建议</li>
      {% endif %}
    </ul>
    <div style="margin-top:20px;padding:15px;background:var(--red-bg);border-radius:12px">
      <h4 style="color:var(--red-primary);margin-bottom:8px">📋 报告概要</h4>
      <p style="font-size:13px;color:#555;line-height:1.8">
        累计服务 <b>{{total_chat}}</b> 人次 | 知识库条目 <b>{{kb_cnt}}</b> 条 |
        综合评分 <b>{{avg_rating}}/5.0</b> | 动态帖子 <b>{{dynamic_cnt}}</b> 篇
      </p>
    </div>
  </div>
</div>
</div>
</main>
<script defer src="https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js"></script>
<script>
function initReportCharts() {
    if(!window.echarts){renderReportFallback();return;}
    var stChart = echarts.init(document.getElementById('sentimentChart'));
    stChart.setOption({
      tooltip:{trigger:'axis'},
      xAxis:{type:'category',data:{{date_labels|tojson}}},
      yAxis:{type:'value',name:'满意度',min:0,max:5},
      series:[{data:{{ratings_7d|tojson}},type:'line',smooth:true,areaStyle:{color:'rgba(76,175,80,0.15)'},lineStyle:{color:'#4caf50'},itemStyle:{color:'#4caf50'}}],
      grid:{left:45,right:15,top:10,bottom:30}
    });
    var hrChart = echarts.init(document.getElementById('hourChart'));
    hrChart.setOption({
      tooltip:{trigger:'axis'},
      xAxis:{type:'category',data:{{hour_keys|tojson}},name:'时'},
      yAxis:{type:'value',name:'对话数'},
      series:[{data:{{hour_vals|tojson}},type:'bar',itemStyle:{color:'#2c5f8a'},barWidth:'60%'}],
      grid:{left:40,right:15,top:10,bottom:30}
    });
    window.addEventListener('resize',function(){stChart.resize();hrChart.resize()});
}
function bootReportCharts(){
    if(window.echarts){initReportCharts();}
    else if((window.__reportWait=(window.__reportWait||0)+1)<20){setTimeout(bootReportCharts,120);}
    else{renderReportFallback();}
}
function renderReportFallback(){
    document.getElementById('sentimentChart').innerHTML='<div style="height:100%;display:flex;align-items:center;justify-content:center;color:#777;background:#faf8f2;border:1px dashed #e8e0d5;border-radius:12px">近7天满意度：{{ratings_7d|tojson}}</div>';
    document.getElementById('hourChart').innerHTML='<div style="height:100%;display:flex;align-items:center;justify-content:center;color:#777;background:#faf8f2;border:1px dashed #e8e0d5;border-radius:12px">活跃时段：{{hour_keys|tojson}}</div>';
}
bootReportCharts();
</script>
{{footer|safe}}
</body></html>''',
        design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), admin_css=get_admin_page_css(),
        top_keywords=top_keywords, max_cnt=max_cnt,
        suggestions=suggestions, total_chat=len(chat_records), kb_cnt=len(LINGSHAN_KB),
        avg_rating=avg_rating, dynamic_cnt=len(dynamic_list),
        date_labels=date_labels, ratings_7d=ratings_7d,
        hour_keys=hour_keys, hour_vals=[hour_dist.get(k, 0) for k in hour_keys])

# ====================== 数字人形象/声音管理 ======================
AVATAR_CONFIG_FILE = os.path.join(DATA_DIR, "avatar_config.json")
DEFAULT_AVATAR = {
    "current_character": "male_guide",
    "current_voice": "zh-CN-XiaoxiaoNeural",
    "greeting": "🏔️ 欢迎来到灵山胜境！我是您的AI导游「小灵」✨",
    "characters": {
        "male_guide": {
            "name": "小灵", "gender": "male", "desc": "阳光男导游",
            "theme": {"primary": "#5b9bd5", "secondary": "#b8d4e8", "bg_top": "#fdfaf5", "bg_bottom": "#e8e0d5",
                      "skin": "#fce8d5", "skin_shadow": "#e8c9a0", "hair": "#3a2a1a", "clothing": "#2c5f8a",
                      "collar": "#e8d5b0", "badge_text": "rgba(255,255,255,0.7)", "mouth": "#c44a4a", "blush": "rgba(255,150,150,0.3)"},
            "badge": "🏔️ 灵山导游", "hair_style": "short", "has_hairpin": True
        },
        "female_guide": {
            "name": "灵悦", "gender": "female", "desc": "温柔女导游",
            "theme": {"primary": "#e09090", "secondary": "#f0d0d0", "bg_top": "#fdfaf5", "bg_bottom": "#e8e0d5",
                      "skin": "#fef0e0", "skin_shadow": "#e8c8b0", "hair": "#1a0a0a", "clothing": "#c0392b",
                      "collar": "#f0d8c0", "badge_text": "rgba(255,255,255,0.8)", "mouth": "#d44a6a", "blush": "rgba(255,130,150,0.35)"},
            "badge": "🌸 灵山导游", "hair_style": "long", "has_hairpin": True
        },
        "zen_monk": {
            "name": "禅心", "gender": "monk", "desc": "禅意僧人",
            "theme": {"primary": "#c9a87c", "secondary": "#e8d5c0", "bg_top": "#fdfaf5", "bg_bottom": "#e8e0d5",
                      "skin": "#f5e6d3", "skin_shadow": "#dcc8a0", "hair": "none", "clothing": "#cc6600",
                      "collar": "#f5e6d3", "badge_text": "rgba(255,255,255,0.7)", "mouth": "#c45a3a", "blush": "rgba(200,140,100,0.25)"},
            "badge": "📿 灵山禅修", "hair_style": "none", "has_hairpin": False
        }
    },
    "voices": {
        "zh-CN-XiaoxiaoNeural": "晓晓(女-温柔)",
        "zh-CN-YunxiNeural": "云希(男-活泼)",
        "zh-CN-YunyangNeural": "云扬(男-专业)",
        "zh-CN-XiaoyiNeural": "晓依(女-亲切)",
    }
}
avatar_config = load_data(AVATAR_CONFIG_FILE, DEFAULT_AVATAR)

# 迁移旧配置格式 → 新格式
if "current_avatar" in avatar_config and "current_character" not in avatar_config:
    avatar_config["current_character"] = "male_guide"
if "avatars" in avatar_config and "characters" not in avatar_config:
    avatar_config["characters"] = DEFAULT_AVATAR["characters"]
    save_data(AVATAR_CONFIG_FILE, avatar_config)

@app.route('/admin/avatar')
@require_admin
def admin_tencent_avatar_page():
    dh_config = get_tencent_dh_config()
    preview_url = build_tencent_dh_bridge_url(dh_config)
    return render_template_string('''
<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width">
<title>数字人形象配置</title>
<style>
{{design_css|safe}}
body{background:var(--warm-white);padding:20px;font-family:"Microsoft YaHei",sans-serif}
.page{max-width:1180px;margin:0 auto;display:grid;grid-template-columns:minmax(0,1fr) 420px;gap:20px}
.header{max-width:1180px;margin:0 auto 20px;background:var(--red-deep);color:#fff;padding:20px 30px;border-radius:16px;display:flex;justify-content:space-between;align-items:center}
.header a{color:#fff;text-decoration:none;padding:8px 16px;background:rgba(255,255,255,0.2);border-radius:20px}
.panel{background:#fff;border:1px solid var(--warm-border);border-radius:12px;padding:22px;box-shadow:0 2px 10px rgba(0,0,0,0.05)}
.section-title{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;margin-bottom:14px}
.section-title h3{margin:0;color:var(--red-primary);font-size:18px}
.section-title p{margin:6px 0 0;color:var(--text-secondary);font-size:13px;line-height:1.7}
.current-pill{white-space:nowrap;background:var(--red-bg);color:var(--red-primary);border:1px solid rgba(196,26,26,.14);border-radius:999px;padding:7px 12px;font-size:12px}
.persona-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin-bottom:16px}
.persona-card{border:1px solid var(--warm-border);border-radius:10px;padding:14px;background:#fff;cursor:pointer;transition:all .2s}
.persona-card:hover{border-color:var(--gold-primary);box-shadow:var(--shadow-md)}
.persona-card.active{border-color:var(--red-primary);background:linear-gradient(180deg,#fff,#fff8f8);box-shadow:0 6px 18px rgba(196,26,26,.10)}
.persona-avatar{width:46px;height:46px;border-radius:50%;display:grid;place-items:center;margin-bottom:10px;background:var(--warm-light);font-weight:700;color:var(--red-primary)}
.persona-name{font-weight:700;color:var(--text-primary);margin-bottom:4px}
.persona-role{font-size:12px;color:var(--text-secondary);line-height:1.55;min-height:38px}
.persona-meta{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0 12px}
.persona-meta span{font-size:11px;color:var(--gold-dark);background:#fbf4df;border:1px solid rgba(201,169,110,.35);border-radius:999px;padding:4px 8px}
.persona-card button{width:100%;padding:8px 12px}
.persona-card.active button{background:#2e7d32}
.switch-note{background:#faf7f1;border:1px solid var(--warm-border);border-radius:10px;padding:12px 14px;color:var(--text-secondary);font-size:12px;line-height:1.7;margin-bottom:16px}
.quick-settings{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;margin-top:14px}
.advanced-panel{margin-top:16px;border:1px solid var(--warm-border);border-radius:10px;background:#fff}
.advanced-panel summary{cursor:pointer;padding:14px 16px;font-weight:700;color:var(--text-primary)}
.advanced-inner{padding:0 16px 16px}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
label{display:block;font-size:13px;color:#555;margin-bottom:6px}
input,select,textarea{width:100%;padding:10px 12px;border:1px solid var(--warm-border);border-radius:8px;font-family:inherit}
textarea{resize:vertical}.full{grid-column:1/-1}.actions{display:flex;gap:10px;margin-top:18px;flex-wrap:wrap}
button{padding:10px 22px;border:0;border-radius:999px;background:var(--red-primary);color:#fff;cursor:pointer}
button.secondary{background:#777}button:disabled{opacity:.55;cursor:not-allowed}.muted{font-size:12px;color:#888;line-height:1.8;margin-top:8px}
.status{margin-top:12px;font-size:13px;color:#777;min-height:20px}
.preview{height:560px;border:1px solid var(--warm-border);border-radius:10px;overflow:hidden;background:#d4d9e1}
.preview iframe{width:100%;height:100%;border:0;display:block}
@media(max-width:900px){.page{grid-template-columns:1fr}.preview{height:420px}.grid,.quick-settings,.persona-grid{grid-template-columns:1fr}}
</style></head><body>
{{nav|safe}}
<div class="header"><h2>数字人形象配置</h2><a href="/admin">返回管理后台</a></div>
<div class="page">
  <div class="panel">
    <div class="section-title">
      <div>
        <h3>导游形象切换</h3>
        <p>在本系统内完成形象方案选择和预览，常规使用不用跳到外部平台。</p>
      </div>
      <div class="current-pill" id="currentProfile">当前：小灵</div>
    </div>
    <div class="persona-grid" id="personaGrid"></div>
    <div class="switch-note">这里的切换会保存为本地数字人方案，并同步欢迎语、缩放、音量等前台展示参数。高级接入参数仍可在下方展开维护。</div>
    <input type="hidden" id="activeProfile">
    <div class="quick-settings">
      <div><label>启用数字人</label><select id="enabled"><option value="true">启用</option><option value="false">关闭</option></select></div>
      <div><label>音量</label><input id="volume"></div>
      <div class="full"><label>欢迎语</label><textarea id="greeting" rows="3"></textarea></div>
    </div>
    <details class="advanced-panel">
      <summary>高级接入参数</summary>
      <div class="advanced-inner">
        <div class="grid">
          <div><label>接入模式</label><select id="embedMode"><option value="sdk">SDK/demo 参数接入</option><option value="h5">H5 完整地址</option></select></div>
          <div><label>数字人类型</label><input id="virtualmanTypeV2"></div>
          <div class="full"><label>H5 完整地址</label><textarea id="h5AppUrl" rows="2"></textarea></div>
          <div><label>SDK Base URL</label><input id="sdk_base_url"></div>
          <div><label>Virtualman Project ID</label><input id="virtualmanProjectId"></div>
          <div class="full"><label>Sign</label><textarea id="sign" rows="3"></textarea></div>
          <div><label>透明通道</label><select id="alphaChannelEnable"><option value="0">关闭</option><option value="1">开启</option></select></div>
          <div><label>显示缩放</label><input id="displayScale"></div>
          <div><label>垂直偏移</label><input id="displayOffsetY"></div>
          <div><label>形象资产 Key</label><input id="assetVirtualmanKey"></div>
        </div>
      </div>
    </details>
    <div class="actions">
      <button id="saveDhBtn" onclick="saveConfig()">保存配置</button>
      <button class="secondary" onclick="resetConfig()">恢复默认</button>
      <button class="secondary" onclick="refreshPreview()">刷新预览</button>
    </div>
    <div class="status" id="saveStatus"></div>
    <div class="muted">前台 AI 导览页会使用这里的同源桥接地址。保存后刷新 /guide 生效。</div>
  </div>
  <div class="panel">
    <h3 style="margin-bottom:12px">实时预览</h3>
    <div class="preview"><iframe id="previewFrame" src="{{preview_url}}" allow="microphone; autoplay; camera; fullscreen"></iframe></div>
    <div class="actions"><button onclick="testSpeak()">测试播报</button><button class="secondary" onclick="stopSpeak()">停止</button></div>
  </div>
</div>
<script>
let config={{config|tojson}};
const personaPresets=[
  {key:'xiaoling',avatar:'灵',name:'小灵',role:'灵山迎宾导游',tags:['亲切','通用'],displayScale:'1.18',displayOffsetY:'0',volume:'1',virtualmanTypeV2:'real_man_2d',greeting:'欢迎来到灵山胜境，我是您的 AI 导游小灵。'},
  {key:'lingyue',avatar:'悦',name:'灵悦',role:'文化讲解员',tags:['温柔','细致'],displayScale:'1.1',displayOffsetY:'0',volume:'0.9',virtualmanTypeV2:'real_man_2d',greeting:'您好，我是灵山文化讲解员灵悦，接下来为您介绍景区亮点。'},
  {key:'chanyin',avatar:'禅',name:'禅音',role:'禅意导览员',tags:['沉稳','舒缓'],displayScale:'1.14',displayOffsetY:'-4',volume:'0.85',virtualmanTypeV2:'real_man_2d',greeting:'欢迎来到灵山胜境，我是禅意导览员禅音，愿这段旅程宁静而充实。'}
];
const fields=['activeProfile','embedMode','h5AppUrl','sdk_base_url','virtualmanProjectId','sign','virtualmanTypeV2','alphaChannelEnable','displayScale','displayOffsetY','volume','assetVirtualmanKey','greeting'];
function setStatus(text,ok){const el=document.getElementById('saveStatus');el.textContent=text||'';el.style.color=ok?'#2e7d32':'#777';}
function renderPersonaGrid(){
  const active=config.activeProfile||'xiaoling';
  const grid=document.getElementById('personaGrid');
  const activeInput=document.getElementById('activeProfile');
  if(activeInput)activeInput.value=active;
  grid.innerHTML=personaPresets.map(p=>`<div class="persona-card ${p.key===active?'active':''}" onclick="switchPersona('${p.key}')">
    <div class="persona-avatar">${p.avatar}</div>
    <div class="persona-name">${p.name}</div>
    <div class="persona-role">${p.role}</div>
    <div class="persona-meta">${p.tags.map(t=>`<span>${t}</span>`).join('')}</div>
    <button type="button">${p.key===active?'当前使用':'切换'}</button>
  </div>`).join('');
  const current=personaPresets.find(p=>p.key===active)||personaPresets[0];
  document.getElementById('currentProfile').textContent='当前：'+current.name;
}
function loadConfig(){document.getElementById('enabled').value=config.enabled?'true':'false';fields.forEach(k=>{const el=document.getElementById(k);if(el)el.value=(config[k]??'');});renderPersonaGrid();}
function collect(){const next={...config,enabled:document.getElementById('enabled').value==='true'};fields.forEach(k=>next[k]=document.getElementById(k).value.trim());return next;}
async function saveConfig(action){const btn=document.getElementById('saveDhBtn');btn.disabled=true;setStatus(action==='switch'?'正在切换形象方案...':'正在保存配置...',false);try{const r=await fetch('/api/tencent-dh/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(collect())});const d=await r.json();if(d.code===1){config=d.config;loadConfig();document.getElementById('previewFrame').src=d.preview_url;setStatus(action==='switch'?'已切换形象方案，前台 /guide 刷新后生效。':'保存成功，前台 /guide 刷新后生效。',true);}else setStatus(d.msg||'保存失败',false);}catch(e){setStatus('网络异常，保存失败',false);}finally{btn.disabled=false;}}
function switchPersona(key){
  const preset=personaPresets.find(p=>p.key===key);
  if(!preset)return;
  config.activeProfile=key;
  ['displayScale','displayOffsetY','volume','virtualmanTypeV2','greeting'].forEach(k=>{config[k]=preset[k];const el=document.getElementById(k);if(el)el.value=preset[k];});
  renderPersonaGrid();
  saveConfig('switch');
}
async function resetConfig(){if(!confirm('确定恢复腾讯云数字人默认配置？'))return;const r=await fetch('/api/tencent-dh/reset',{method:'POST'});const d=await r.json();config=d.config;loadConfig();document.getElementById('previewFrame').src=d.preview_url;setStatus('已恢复默认配置',true);}
function refreshPreview(){document.getElementById('previewFrame').src=document.getElementById('previewFrame').src;}
function testSpeak(){document.getElementById('previewFrame').contentWindow.postMessage({type:'tencent-dh-speak',text:'欢迎来到灵山胜境，我是您的 AI 导游小灵。',volume:config.volume||'1'},'*');}
function stopSpeak(){document.getElementById('previewFrame').contentWindow.postMessage({type:'tencent-dh-stop'},'*');}
loadConfig();
</script></body></html>
''', design_css=get_design_system_css(), nav=get_nav_bar(), config=dh_config, preview_url=preview_url)


@app.route('/api/tencent-dh/save', methods=['POST'])
@require_admin
def api_tencent_dh_save():
    global tencent_dh_config
    data = request.get_json() or {}
    if not isinstance(data, dict):
        return jsonify({"code": 0, "msg": "invalid config"}), 400
    next_config = get_tencent_dh_config()
    allowed = {
        "enabled", "activeProfile", "embedMode", "h5AppUrl", "sdk_base_url", "virtualmanProjectId", "sign",
        "virtualmanTypeV2", "alphaChannelEnable", "displayScale", "displayOffsetY",
        "volume", "assetVirtualmanKey", "greeting"
    }
    for key in allowed:
        if key in data:
            next_config[key] = data.get(key)
    next_config["enabled"] = bool(next_config.get("enabled"))
    next_config["embedMode"] = next_config.get("embedMode") if next_config.get("embedMode") in ("sdk", "h5") else "sdk"
    next_config["h5AppUrl"] = sanitize_tencent_h5_url(next_config.get("h5AppUrl", ""))
    h5_base_url, h5_params = parse_tencent_h5_url(next_config.get("h5AppUrl", ""))
    if h5_base_url:
        next_config["sdk_base_url"] = h5_base_url
    for source_key, config_key in (
        ("virtualmanProjectId", "virtualmanProjectId"),
        ("sign", "sign"),
        ("virtualmanTypeV2", "virtualmanTypeV2"),
        ("alphaChannelEnable", "alphaChannelEnable"),
        ("assetVirtualmanKey", "assetVirtualmanKey"),
        ("isShowSubtitle", "isShowSubtitle"),
        ("subtitleOrigins", "subtitleOrigins"),
    ):
        if source_key in h5_params:
            next_config[config_key] = h5_params[source_key]
    next_config["isOpenAI"] = "false"
    next_config["alphaChannelEnable"] = str(next_config.get("alphaChannelEnable", "0"))
    for key, default in (("displayScale", "0.92"), ("displayOffsetY", "0"), ("volume", "1")):
        raw = str(next_config.get(key, default)).strip()
        try:
            value = float(raw)
            if key == "volume":
                value = min(1.0, max(0.0, value))
            if key == "displayScale":
                value = min(1.6, max(0.35, value))
            next_config[key] = str(value)
        except Exception:
            next_config[key] = default
    if not str(next_config.get("sdk_base_url", "")).strip():
        next_config["sdk_base_url"] = DEFAULT_TENCENT_DH_CONFIG["sdk_base_url"]
    tencent_dh_config = next_config
    save_data(TENCENT_DH_CONFIG_FILE, tencent_dh_config)
    return jsonify({"code": 1, "config": get_tencent_dh_config(), "preview_url": build_tencent_dh_bridge_url(next_config)})


@app.route('/api/tencent-dh/reset', methods=['POST'])
@require_admin
def api_tencent_dh_reset():
    global tencent_dh_config
    tencent_dh_config = dict(DEFAULT_TENCENT_DH_CONFIG)
    save_data(TENCENT_DH_CONFIG_FILE, tencent_dh_config)
    return jsonify({"code": 1, "config": get_tencent_dh_config(), "preview_url": build_tencent_dh_bridge_url(tencent_dh_config)})


@app.route('/admin/avatar-legacy')
@require_admin
def admin_avatar_page():
    return render_template_string('''
<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width"><title>数字人形象 & 声音配置</title>
<style>
body{background:var(--warm-white);padding:20px;font-family:"Microsoft YaHei",sans-serif}
.header{background:var(--red-primary);color:#fff;padding:25px 30px;border-radius:16px;margin-bottom:20px;display:flex;justify-content:space-between;align-items:center;max-width:960px;margin-left:auto;margin-right:auto}
.header a{color:#fff;text-decoration:none;padding:8px 16px;background:rgba(255,255,255,0.2);border-radius:20px}
.container{max-width:960px;margin:0 auto;display:grid;grid-template-columns:1fr 1fr;gap:20px}
@media(max-width:768px){.container{grid-template-columns:1fr}}
.left-col{display:flex;flex-direction:column;gap:20px}
.right-col{display:flex;flex-direction:column;gap:20px}
.panel{background:#fff;border-radius:16px;padding:25px;box-shadow:0 2px 10px rgba(0,0,0,0.05)}
.panel h3{color:var(--red-primary);margin-bottom:15px;font-size:16px}
.char-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.char-card{border:2px solid #e0eef8;border-radius:14px;padding:12px 8px;text-align:center;cursor:pointer;transition:all 0.25s}
.char-card:hover{border-color:var(--red-primary);box-shadow:0 3px 12px rgba(44,95,138,0.12)}
.char-card.active{border-color:#4caf50;background:#f0faf4;box-shadow:0 3px 12px rgba(76,175,80,0.2)}
.char-card canvas{width:80px;height:80px;border-radius:50%;margin-bottom:6px;display:block;margin-left:auto;margin-right:auto}
.char-card .cname{font-weight:bold;color:var(--red-primary);font-size:13px}
.char-card .cdesc{font-size:11px;color:#999}
.voice-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:8px}
.voice-card{border:2px solid #e0eef8;border-radius:12px;padding:10px 14px;text-align:center;cursor:pointer;transition:all 0.2s}
.voice-card:hover{border-color:#2c5f8a}
.voice-card.active{border-color:#4caf50;background:#f0faf4}
.voice-card .vname{font-weight:bold;color:var(--red-primary);font-size:13px}
.voice-card .vdesc{font-size:11px;color:var(--text-muted);margin-top:2px}
input,textarea{width:100%;padding:10px 12px;border-radius:10px;border:1px solid var(--warm-border);margin:6px 0;font-size:13px;box-sizing:border-box}
.color-row{display:flex;gap:8px;align-items:center;margin:8px 0}
.color-row label{min-width:50px;font-size:12px;color:#555}
input[type=color]{width:36px;height:28px;border:1px solid #ddd;border-radius:6px;padding:2px;cursor:pointer}
button{padding:10px 24px;background:var(--red-primary);color:#fff;border:none;border-radius:25px;cursor:pointer;font-size:14px}
button:hover{opacity:0.9}
.preview-canvas-wrap{text-align:center;background:rgba(0,0,0,0.05);border-radius:16px;overflow:hidden;position:relative}
.preview-canvas-wrap canvas{display:block;margin:0 auto}
.preview-info{text-align:center;padding:10px 0;color:var(--red-primary);font-weight:bold}
.btn-row{display:flex;gap:10px;margin-top:12px}
.btn-row button{flex:1}
</style></head><body>
<div class="header"><h2>🎨 数字人形象 & 声音配置</h2><a href="/admin">← 返回管理后台</a></div>
<div class="container">
<div class="left-col">
  <div class="panel">
    <h3>👤 角色风格</h3>
    <div class="char-grid" id="charGrid"></div>
  </div>
  <div class="panel">
    <h3>🎙️ 语音选择</h3>
    <div class="voice-grid" id="voiceGrid"></div>
  </div>
  <div class="panel">
    <h3>💬 欢迎语</h3>
    <textarea id="greetingInput" rows="3" placeholder="设置开场欢迎语..."></textarea>
    <div class="btn-row">
      <button onclick="saveConfig()">💾 保存配置</button>
      <button onclick="resetConfig()" style="background:#999">🔄 恢复默认</button>
    </div>
  </div>
</div>
<div class="right-col">
  <div class="panel">
    <h3>🖼️ 实时预览</h3>
    <div class="preview-canvas-wrap" id="previewWrap">
      <canvas id="previewCanvas" width="340" height="420"></canvas>
    </div>
    <div class="preview-info" id="previewName"></div>
  </div>
  <div class="panel">
    <h3>🎨 颜色主题</h3>
    <div class="color-row"><label>主色</label><input type="color" id="cPrimary" onchange="applyColors()"></div>
    <div class="color-row"><label>肤色</label><input type="color" id="cSkin" onchange="applyColors()"></div>
    <div class="color-row"><label>发色</label><input type="color" id="cHair" onchange="applyColors()"></div>
    <div class="color-row"><label>服装</label><input type="color" id="cClothing" onchange="applyColors()"></div>
    <div class="color-row"><label>点缀</label><input type="color" id="cAccent" onchange="applyColors()"></div>
    <div style="margin-top:10px"><label style="font-size:13px;color:#555">铭牌文字</label><input type="text" id="badgeInput" placeholder="🏔️ 灵山导游" onchange="applyColors()"></div>
  </div>
</div>
</div>
<script>
let config = {{config|tojson}};
let currentCharKey = config.current_character || 'male_guide';

// ========== 迷你 Canvas 预览 ==========
const prevCanvas = document.getElementById('previewCanvas');
const pctx = prevCanvas.getContext('2d');
let prevMouth = 0.15, prevBlink = 1;

// 绘制迷你角色
function drawMiniChar(theme, gender, badge, hairStyle, hasPin) {
    const w = prevCanvas.width, h = prevCanvas.height, cx = w/2, cy = h*0.38, hr = Math.min(w,h)*0.28;
    pctx.clearRect(0, 0, w, h);
    // 背景
    const bg = pctx.createLinearGradient(0,0,0,h);
    bg.addColorStop(0, theme.bg_top||'#1a3a4a'); bg.addColorStop(0.5, theme.primary); bg.addColorStop(1, theme.bg_bottom||'#0d2137');
    pctx.fillStyle = bg; pctx.fillRect(0,0,w,h);
    // 光环
    pctx.beginPath(); pctx.arc(cx, cy, hr+18, 0, Math.PI*2); pctx.fillStyle = 'rgba(255,215,0,0.06)'; pctx.fill();
    // 身体
    const bt = cy + hr - 10;
    pctx.beginPath(); pctx.moveTo(cx - hr*0.85, bt); pctx.lineTo(cx - hr*0.6, h); pctx.lineTo(cx + hr*0.6, h); pctx.lineTo(cx + hr*0.85, bt); pctx.closePath();
    const bg2 = pctx.createLinearGradient(0, bt, 0, h);
    bg2.addColorStop(0, theme.clothing); bg2.addColorStop(0.5, theme.secondary); bg2.addColorStop(1, theme.bg_bottom||'#0d2137');
    pctx.fillStyle = bg2; pctx.fill();
    // 衣领
    pctx.beginPath(); pctx.moveTo(cx, cy + hr - 5); pctx.lineTo(cx - 22, bt + 30); pctx.lineTo(cx + 22, bt + 30); pctx.closePath();
    pctx.fillStyle = theme.collar; pctx.fill();
    // 脸
    pctx.beginPath(); pctx.arc(cx, cy, hr, 0, Math.PI*2);
    const fg = pctx.createRadialGradient(cx - hr*0.2, cy - hr*0.25, hr*0.1, cx, cy, hr);
    fg.addColorStop(0, theme.skin); fg.addColorStop(0.7, theme.skin_shadow); fg.addColorStop(1, 'rgba(0,0,0,0.2)');
    pctx.fillStyle = fg; pctx.fill();
    // 头发
    if (hairStyle !== 'none') {
        pctx.beginPath(); pctx.arc(cx, cy - hr*0.15, hr + 3, Math.PI, Math.PI*2); pctx.fillStyle = theme.hair; pctx.fill();
        if (hairStyle === 'long') {
            pctx.beginPath(); pctx.moveTo(cx - hr - 3, cy - hr*0.1); pctx.lineTo(cx - hr*0.8, cy + hr*0.8); pctx.lineTo(cx - hr*0.3, cy + hr*0.2); pctx.fillStyle = theme.hair; pctx.fill();
            pctx.beginPath(); pctx.moveTo(cx + hr + 3, cy - hr*0.1); pctx.lineTo(cx + hr*0.8, cy + hr*0.8); pctx.lineTo(cx + hr*0.3, cy + hr*0.2); pctx.fillStyle = theme.hair; pctx.fill();
        }
        pctx.beginPath(); pctx.ellipse(cx, cy - hr - 10, hr*0.45, hr*0.25, 0, 0, Math.PI*2); pctx.fillStyle = theme.hair; pctx.fill();
        if (hasPin) { pctx.beginPath(); pctx.moveTo(cx - 15, cy - hr - 12); pctx.lineTo(cx + 20, cy - hr - 18); pctx.lineWidth = 2; pctx.strokeStyle = theme.accent; pctx.stroke(); pctx.lineWidth = 1; }
    }
    // 眉
    [-1,1].forEach(s => { pctx.beginPath(); pctx.moveTo(cx + s*hr*0.3 - hr*0.2, cy - hr*0.2); pctx.quadraticCurveTo(cx + s*hr*0.3, cy - hr*0.28, cx + s*hr*0.3 + hr*0.2, cy - hr*0.2); pctx.strokeStyle = theme.hair; pctx.lineWidth = 2; pctx.stroke(); pctx.lineWidth = 1; });
    // 眼
    [-1,1].forEach(s => {
        const ex = cx + s*hr*0.28, ey = cy - hr*0.02, ew = hr*0.15, eh = hr*0.18 * prevBlink;
        pctx.beginPath(); pctx.ellipse(ex, ey, ew, eh, 0, 0, Math.PI*2); pctx.fillStyle = '#fff'; pctx.fill();
        pctx.strokeStyle = theme.hair; pctx.lineWidth = 1.5; pctx.stroke(); pctx.lineWidth = 1;
        if (prevBlink > 0.2) { pctx.beginPath(); pctx.arc(ex+ew*0.1, ey, ew*0.35, 0, Math.PI*2); pctx.fillStyle='#1a0a05'; pctx.fill(); pctx.beginPath(); pctx.arc(ex+ew*0.25, ey-ew*0.2, ew*0.12, 0, Math.PI*2); pctx.fillStyle='#fff'; pctx.fill(); }
    });
    // 鼻
    pctx.beginPath(); pctx.ellipse(cx, cy+hr*0.1, hr*0.04, hr*0.06, 0, 0, Math.PI*2); pctx.fillStyle = theme.skin_shadow; pctx.fill();
    // 嘴
    const mY = cy+hr*0.28, mw2 = hr*0.2, mh2 = hr*0.08 + prevMouth * hr*0.15;
    pctx.beginPath(); pctx.ellipse(cx, mY, mw2, Math.max(mh2,2), 0, 0, Math.PI*2); pctx.fillStyle = theme.mouth; pctx.fill();
    // 腮红
    [-1,1].forEach(s => { pctx.beginPath(); pctx.ellipse(cx + s*hr*0.45, cy + hr*0.15, hr*0.1, hr*0.06, 0, 0, Math.PI*2); pctx.fillStyle = theme.blush; pctx.fill(); });
    // 铭牌
    pctx.fillStyle='rgba(255,255,255,0.15)'; pctx.fillRect(cx - 42, bt + 45, 84, 22);
    pctx.fillStyle = theme.badge_text; pctx.font='bold 10px "Microsoft YaHei"'; pctx.textAlign='center'; pctx.fillText(badge, cx, bt + 61); pctx.textAlign='start';
}

let previewAnimId;
function startPreviewAnim() {
    let t=0;
    function loop() {
        t++; if(t>100 && Math.random()<0.02) { t=0; prevBlink=0.05; }
        prevBlink = Math.min(1, prevBlink + 0.08);
        prevMouth = 0.1 + 0.05 * Math.sin(Date.now()*0.003);
        const char = config.characters[currentCharKey] || {};
        drawMiniChar(char.theme, char.gender, document.getElementById('badgeInput').value||char.badge, char.hair_style, char.has_hairpin);
        previewAnimId = requestAnimationFrame(loop);
    }
    loop();
}

// ========== UI 渲染 ==========
function render(){
    let cHtml='', vHtml='';
    Object.entries(config.characters).forEach(([k,v])=>{
        cHtml+=`<div class="char-card ${k==currentCharKey?'active':''}" onclick="selChar('${k}')"><canvas id="mini_${k}" width="80" height="80"></canvas><div class="cname">${v.name}</div><div class="cdesc">${v.desc}</div></div>`;
    });
    Object.entries(config.voices).forEach(([k,v])=>{
        vHtml+=`<div class="voice-card ${k==config.current_voice?'active':''}" onclick="selVoice('${k}')"><div class="vname">${v}</div><div class="vdesc">${k}</div></div>`;
    });
    document.getElementById('charGrid').innerHTML=cHtml;
    document.getElementById('voiceGrid').innerHTML=vHtml;
    document.getElementById('greetingInput').value=config.greeting||'';
    // 渲染缩略图
    setTimeout(()=>{
        Object.entries(config.characters).forEach(([k,v])=>{
            const mc = document.getElementById('mini_'+k);
            if(!mc) return;
            const mctx = mc.getContext('2d');
            const hr2=30, cx2=40, cy2=32;
            mctx.clearRect(0,0,80,80);
            // 脸
            mctx.beginPath(); mctx.arc(cx2, cy2, hr2, 0, Math.PI*2);
            const fg2 = mctx.createRadialGradient(cx2 - hr2*0.2, cy2 - hr2*0.25, hr2*0.1, cx2, cy2, hr2);
            fg2.addColorStop(0, v.theme.skin); fg2.addColorStop(0.7, v.theme.skin_shadow); fg2.addColorStop(1, 'rgba(0,0,0,0.2)');
            mctx.fillStyle = fg2; mctx.fill();
            // 头发
            if(v.hair_style !== 'none') {
                mctx.beginPath(); mctx.arc(cx2, cy2 - hr2*0.15, hr2 + 2, Math.PI, Math.PI*2); mctx.fillStyle = v.theme.hair; mctx.fill();
                mctx.beginPath(); mctx.ellipse(cx2, cy2 - hr2 - 7, hr2*0.45, hr2*0.25, 0, 0, Math.PI*2); mctx.fillStyle = v.theme.hair; mctx.fill();
            }
            // 眼
            [-1,1].forEach(s=>{mctx.beginPath();mctx.ellipse(cx2+s*hr2*0.28, cy2-hr2*0.02, hr2*0.15, hr2*0.18, 0, 0, Math.PI*2);mctx.fillStyle='#fff';mctx.fill();mctx.beginPath();mctx.arc(cx2+s*hr2*0.28+hr2*0.015, cy2-hr2*0.02, hr2*0.05,0,Math.PI*2);mctx.fillStyle='#1a0a05';mctx.fill();});
            // 嘴
            mctx.beginPath(); mctx.ellipse(cx2, cy2+hr2*0.28, hr2*0.2, hr2*0.08, 0, 0, Math.PI*2); mctx.fillStyle = v.theme.mouth; mctx.fill();
            // 铭牌
            mctx.fillStyle='rgba(255,255,255,0.15)'; mctx.fillRect(cx2 - 35, cy2+hr2+5, 70, 18);
        });
    }, 50);
    applyColors();
}

function selChar(k) {
    currentCharKey = k;
    applyColors();
    render();
}

function selVoice(k) { config.current_voice = k; render(); }

function applyColors() {
    const char = config.characters[currentCharKey] || {};
    const t = char.theme || {};
    const setVal = (id, val) => { const el = document.getElementById(id); if(el) el.value = val; };
    setVal('cPrimary', t.primary||'#2c5f8a');
    setVal('cSkin', t.skin||'#fce8d5');
    setVal('cHair', t.hair||'#3a2a1a');
    setVal('cClothing', t.clothing||'#2c5f8a');
    setVal('cAccent', t.accent||'#d4a853');
    document.getElementById('badgeInput').value = char.badge || '';
    document.getElementById('previewName').textContent = char.name || '';
    // 更新主题到 character
    updateCharTheme();
}

function updateCharTheme() {
    const char = config.characters[currentCharKey];
    if (!char) return;
    const t = char.theme;
    t.primary = document.getElementById('cPrimary').value;
    t.secondary = t.primary.replace(/^#([0-9a-fA-F]+)/, (_,h) => '#' + h.split('').map(c => Math.max(0, parseInt(c,16)-2).toString(16)).join(''));
    t.skin = document.getElementById('cSkin').value;
    t.hair = document.getElementById('cHair').value;
    t.clothing = document.getElementById('cClothing').value;
    t.accent = document.getElementById('cAccent').value;
    char.badge = document.getElementById('badgeInput').value.trim() || char.badge;
    // 自动生成 secondary, bg 等衍生颜色
    t.secondary = darkenColor(t.primary, 0.3);
    t.bg_top = darkenColor(t.primary, 0.5);
    t.bg_bottom = darkenColor(t.primary, 0.7);
    t.skin_shadow = darkenColor(t.skin, 0.15);
    t.collar = mixColor(t.skin, t.clothing, 0.5);
    t.badge_text = 'rgba(255,255,255,0.7)';
    t.blush = t.gender === 'male' || t.gender === 'monk' ? 'rgba(255,150,150,0.3)' : 'rgba(255,130,150,0.35)';
}

function darkenColor(hex, factor) {
    const r = parseInt(hex.slice(1,3),16), g = parseInt(hex.slice(3,5),16), b = parseInt(hex.slice(5,7),16);
    const d = c => Math.max(0, Math.floor(c * (1 - factor)));
    return '#' + [d(r), d(g), d(b)].map(c => c.toString(16).padStart(2,'0')).join('');
}

function mixColor(c1, c2, r) {
    const p = h => [parseInt(h.slice(1,3),16), parseInt(h.slice(3,5),16), parseInt(h.slice(5,7),16)];
    const [r1,g1,b1] = p(c1), [r2,g2,b2] = p(c2);
    return '#' + [Math.round(r1*(1-r)+r2*r), Math.round(g1*(1-r)+g2*r), Math.round(b1*(1-r)+b2*r)].map(c => c.toString(16).padStart(2,'0')).join('');
}

async function saveConfig() {
    config.current_character = currentCharKey;
    config.greeting = document.getElementById('greetingInput').value.trim();
    updateCharTheme();
    let r = await fetch('/api/avatar/save', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(config)});
    let d = await r.json();
    alert(d.code==1 ? '✅ 保存成功！刷新首页即可看到新形象' : '❌ 保存失败');
}

async function resetConfig() {
    if (!confirm('确定恢复默认数字人配置？')) return;
    let r = await fetch('/api/avatar/reset', {method:'POST'});
    let d = await r.json();
    if (d.code==1) { alert('已恢复默认'); location.reload(); }
    else { alert('恢复失败'); }
}

render();
startPreviewAnim();
{{footer|safe}}
</script></body></html>''', design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), config=avatar_config)

@app.route('/api/avatar/save', methods=['POST'])
def api_avatar_save():
    global avatar_config
    data = request.get_json()
    if isinstance(data, dict):
        avatar_config.update(data)
        save_data(AVATAR_CONFIG_FILE, avatar_config)
    return jsonify({"code": 1})

@app.route('/api/avatar/config')
def api_avatar_config():
    return jsonify(avatar_config)

@app.route('/api/avatar/reset', methods=['POST'])
def api_avatar_reset():
    global avatar_config
    avatar_config = dict(DEFAULT_AVATAR)
    save_data(AVATAR_CONFIG_FILE, avatar_config)
    return jsonify({"code": 1, "msg": "已恢复默认"})

# ====================== API测试接口 ======================
@app.route('/test-api')
def test_api():
    """测试千帆API连接"""
    test_session_id = "test_" + str(uuid.uuid4())
    logger.info(f"开始API测试, session_id={test_session_id}")

    result = {
        "app_id": APP_ID,
        "token_prefix": TOKEN[:20] + "..." if TOKEN else "未配置",
        "dh_mode": "Live2D",
        "live2d_model": LIVE2D_MODEL_NAME,
        "tts_endpoint": TTS_ENDPOINT,
        "steps": []
    }

    # 步骤1: 创建会话
    try:
        conv_url = "https://qianfan.baidubce.com/v2/app/conversation"
        conv_res = requests.post(conv_url, headers=HEADERS, json={"app_id": APP_ID}, timeout=10)
        result["steps"].append({
            "step": "创建会话",
            "status_code": conv_res.status_code,
            "response": conv_res.text[:500]
        })
        if conv_res.status_code == 200:
            conv_json = conv_res.json()
            conversation_id = conv_json.get("conversation_id", "")
            result["conversation_id"] = conversation_id
        else:
            result["error"] = f"创建会话失败: {conv_res.status_code}"
            return jsonify(result)
    except Exception as e:
        result["steps"].append({"step": "创建会话", "error": str(e)})
        result["error"] = str(e)
        return jsonify(result)

    # 步骤2: 发送测试对话 (SSE流式)
    if conversation_id:
        try:
            run_url = "https://qianfan.baidubce.com/v2/app/conversation/runs"
            payload = {
                "app_id": APP_ID,
                "conversation_id": conversation_id,
                "query": "你好，请简单介绍一下你自己。",
                "stream": AGENT_STREAMING_ENABLED
            }
            run_res = requests.post(run_url, headers=HEADERS, json=payload, timeout=120, stream=True)
            result["steps"].append({
                "step": "发送SSE流式对话",
                "status_code": run_res.status_code,
            })

            if run_res.status_code == 200:
                answer = ""
                oral = ""
                chunk_count = 0
                for line in run_res.iter_lines(decode_unicode=True):
                    if not line or not line.startswith("data: "):
                        continue
                    data_str = line[6:]
                    if data_str == "[DONE]":
                        break
                    try:
                        data = json.loads(data_str)
                        chunk_count += 1
                        chunk_answer = data.get("answer", "")
                        if chunk_answer:
                            answer += chunk_answer
                        for event in data.get("content", []):
                            if isinstance(event, dict) and event.get("content_type") == "oral_text":
                                detail = event.get("outputs", {}).get("text", event.get("detail", ""))
                                if isinstance(detail, dict):
                                    oral += detail.get("text", str(detail))
                                else:
                                    oral += str(detail) if detail else ""
                        if data.get("is_completion"):
                            break
                    except json.JSONDecodeError:
                        continue

                final = oral if oral else answer
                result["chunk_count"] = chunk_count
                result["answer"] = final[:300] if final else "(空)"
                result["answer_length"] = len(final)
                result["has_oral_text"] = bool(oral)
                if not final:
                    result["error"] = "未能提取到有效回答"
            else:
                result["error"] = f"对话失败: {run_res.status_code}"
        except Exception as e:
            result["steps"].append({"step": "发送对话", "error": str(e)})
            result["error"] = str(e)

    return jsonify(result)


def test_api_direct():
    """独立测试函数：直接测试千帆API（不依赖Flask）"""
    import sys
    # 设置stdout为UTF-8编码以避免emoji编码问题
    if sys.stdout.encoding != 'utf-8':
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    print("=" * 60)
    print("[TEST] 百度千帆 AppBuilder API 直接测试")
    print(f"[CONFIG] App ID: {APP_ID}")
    print(f"[CONFIG] Token: {TOKEN[:25]}...")
    print(f"[CONFIG] Headers: {HEADERS}")
    print("=" * 60)

    # 步骤1: 创建会话
    print("\n[STEP1] 创建会话...")
    try:
        conv_url = "https://qianfan.baidubce.com/v2/app/conversation"
        conv_res = requests.post(conv_url, headers=HEADERS, json={"app_id": APP_ID}, timeout=10)
        print(f"  Status: {conv_res.status_code}")
        print(f"  Response: {conv_res.text[:500]}")
        if conv_res.status_code != 200:
            print("[FAIL] 创建会话失败!")
            return
        conv_json = conv_res.json()
        conversation_id = conv_json.get("conversation_id", "")
        print(f"[OK] 会话ID: {conversation_id}")
    except Exception as e:
        print(f"[FAIL] 异常: {e}")
        return

    # 步骤2: 发送对话 (使用SSE流式)
    print("\n[STEP2] 发送SSE流式测试对话...")
    try:
        run_url = "https://qianfan.baidubce.com/v2/app/conversation/runs"
        payload = {
            "app_id": APP_ID,
            "conversation_id": conversation_id,
            "query": "你好！请简单介绍一下灵山胜境。",
            "stream": AGENT_STREAMING_ENABLED  # 数字人智能体必须使用流式
        }
        run_res = requests.post(run_url, headers=HEADERS, json=payload, timeout=120, stream=True)
        print(f"  Status: {run_res.status_code}")

        if run_res.status_code != 200:
            print(f"[FAIL] 对话请求失败! {run_res.text[:500]}")
            return

        # 解析SSE流
        answer = ""
        oral_text = ""
        chunk_count = 0
        print("  接收SSE流数据...")
        for line in run_res.iter_lines(decode_unicode=True):
            if not line:
                continue
            if line.startswith("data: "):
                data_str = line[6:]
                if data_str == "[DONE]":
                    print("  [DONE] 流结束")
                    break
                try:
                    data = json.loads(data_str)
                    chunk_count += 1
                    chunk_answer = data.get("answer", "")
                    if chunk_answer:
                        answer += chunk_answer
                    # 检查数字人口播文本
                    events = data.get("content", [])
                    if isinstance(events, list):
                        for event in events:
                            ct = event.get("content_type", "")
                            if ct == "oral_text":
                                detail = event.get("outputs", {}).get("text", event.get("detail", ""))
                                if isinstance(detail, dict):
                                    oral_text += detail.get("text", str(detail))
                                else:
                                    oral_text += str(detail) if detail else ""
                    # 显示进度
                    if chunk_count <= 3:
                        print(f"  Chunk {chunk_count}: keys={list(data.keys())}, answer='{chunk_answer[:50]}', is_completion={data.get('is_completion')}")
                        if events:
                            for e in events:
                                print(f"    Event: type={e.get('event_type')}, content_type={e.get('content_type')}")
                    if data.get("is_completion"):
                        print("  [COMPLETION] 完整响应结束")
                        break
                except json.JSONDecodeError:
                    print(f"  JSON parse error: {data_str[:100]}")
                    continue

        print(f"\n  总chunks: {chunk_count}")
        print(f"  累加answer ({len(answer)}字): {answer[:200]}")
        if oral_text:
            print(f"  数字人口播 ({len(oral_text)}字): {oral_text[:200]}")

        final_answer = oral_text if oral_text else answer
        if final_answer:
            print(f"\n[OK] 最终回答: {final_answer[:200]}")
        else:
            print("[WARN] 未能提取到有效回答!")
    except Exception as e:
        import traceback
        print(f"[FAIL] 异常: {e}")
        traceback.print_exc()


# ====================== 赛题优化：智游规划与运营洞察 ======================
@app.route('/api/smart-plan', methods=['POST'])
def api_smart_plan():
    data = request.get_json(silent=True) or {}
    plan = build_smart_itinerary(
        data.get("preference", "历史文化爱好者"),
        data.get("hours", 5),
        data.get("group_size", 2),
        data.get("visit_date", "")
    )
    return jsonify({"ok": True, "plan": plan})


@app.route('/api/operation/insights')
def api_operation_insights():
    stats = tourist_stats or {}
    monthly = stats.get("monthly_visits", {})
    satisfaction = stats.get("satisfaction_by_type", {})
    stay = stats.get("stay_by_type", {})
    peak_months = sorted(monthly.items(), key=lambda x: x[1], reverse=True)[:3] if monthly else []
    low_months = sorted(monthly.items(), key=lambda x: x[1])[:3] if monthly else []
    low_satisfaction = sorted(satisfaction.items(), key=lambda x: x[1])[:3] if satisfaction else []
    long_stay = sorted(stay.items(), key=lambda x: x[1], reverse=True)[:3] if stay else []
    suggestions = []
    if peak_months:
        suggestions.append(f"高峰月份集中在{','.join([str(m) + '月' for m, _ in peak_months])}，建议提前开放分时预约与错峰导览。")
    if low_satisfaction:
        suggestions.append(f"满意度较低类型为{low_satisfaction[0][0]}，建议补充问答知识、排队提示和服务引导。")
    if long_stay:
        suggestions.append(f"{long_stay[0][0]}停留时间最长，可重点配置餐饮、休憩和二次消费推荐。")
    suggestions.append("数字人侧重点：游客端回答“怎么玩”，管理端回答“为什么这么安排”和“如何调度资源”。")
    return jsonify({
        "total_rows": stats.get("total_rows", 0),
        "total_tourists": stats.get("total_tourists", 0),
        "peak_months": peak_months,
        "low_months": low_months,
        "low_satisfaction": low_satisfaction,
        "long_stay": long_stay,
        "suggestions": suggestions
    })


@app.route('/smart-plan')
def smart_plan_page():
    today = datetime.date.today().isoformat()
    preferences = list(ROUTE_PRESETS.keys())
    return render_template_string('''
<!DOCTYPE html><html lang="zh-CN"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width">
<title>灵山胜境 智游规划</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}
body{background:var(--warm-white);color:var(--text-primary);min-height:100vh;}
.page{padding:116px 24px 56px;max-width:1240px;margin:0 auto;}
.hero{display:grid;grid-template-columns:minmax(0,1fr) 360px;gap:28px;align-items:stretch;margin-bottom:24px;}
.hero-main{background:#fff;border:1px solid var(--warm-border);box-shadow:0 8px 24px rgba(44,28,10,.06);padding:28px;border-radius:10px;}
.kicker{font-size:13px;letter-spacing:3px;color:var(--gold-primary);font-weight:700;margin-bottom:12px;}
h1{font-size:34px;letter-spacing:2px;color:var(--red-deep);margin:0 0 12px;}
.lead{font-size:15px;line-height:1.9;color:var(--text-secondary);max-width:780px;}
.score-card{background:var(--nav-layer);border:1px solid var(--warm-border);padding:22px;border-radius:10px;box-shadow:0 8px 24px rgba(44,28,10,.05);}
.score-card strong{display:block;font-size:30px;color:var(--red-primary);margin:6px 0;}
.form-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;background:#fff;border:1px solid var(--warm-border);padding:18px;border-radius:10px;margin-bottom:18px;}
label{font-size:12px;color:var(--text-secondary);display:block;margin-bottom:6px;}
select,input{width:100%;box-sizing:border-box;padding:11px 12px;border:1px solid var(--warm-border);border-radius:8px;background:#fff;color:var(--text-primary);}
.btn{border:0;border-radius:8px;padding:12px 18px;background:var(--red-primary);color:#fff;cursor:pointer;font-weight:700;letter-spacing:1px;}
.btn:hover{background:var(--red-deep);}
.result{display:grid;grid-template-columns:1.3fr .7fr;gap:18px;}
.panel{background:#fff;border:1px solid var(--warm-border);border-radius:10px;padding:20px;box-shadow:0 6px 18px rgba(44,28,10,.05);}
.panel h3{margin:0 0 14px;color:var(--red-deep);letter-spacing:1px;}
.timeline{display:grid;gap:10px;}
.poi{display:grid;grid-template-columns:84px 1fr;gap:12px;padding:14px;border:1px solid var(--warm-border);border-radius:8px;background:var(--warm-light);}
.poi .time{font-weight:700;color:var(--gold-primary);}
.poi h4{margin:0 0 6px;color:var(--text-primary);}
.poi p{margin:0 0 6px;color:var(--text-secondary);line-height:1.7;font-size:13px;}
.meta{display:grid;gap:10px;}
.metric{padding:14px;border:1px solid var(--warm-border);border-radius:8px;background:var(--warm-light);}
.metric span{font-size:12px;color:var(--text-secondary);}
.metric strong{display:block;margin-top:4px;font-size:22px;color:var(--red-primary);}
.basis{font-size:12px;color:var(--text-muted);line-height:1.8;margin-top:12px;}
@media(max-width:900px){.page{padding:92px 12px 40px}.hero,.result{grid-template-columns:1fr}.form-grid{grid-template-columns:1fr 1fr}.hero-main{padding:20px}h1{font-size:26px}}
@media(max-width:560px){.form-grid{grid-template-columns:1fr}.poi{grid-template-columns:1fr}}
</style></head><body>
{{nav|safe}}
<main class="page">
  <section class="hero">
    <div class="hero-main">
      <div class="kicker">A5 景区导览服务 AI 数字人 · 赛题能力优化</div>
      <h1>游客画像驱动的灵山智游规划</h1>
      <p class="lead">把赛题资料包中的景点结构化数据、灵山历史文化指南与游客行为数据结合起来，为游客生成可解释路线；同时给管理端提供客流、满意度和资源调度依据。</p>
    </div>
    <div class="score-card">
      <div>数据底座</div>
      <strong>14万+</strong>
      <p class="lead" style="font-size:13px;margin:0">游客行为记录参与客流预测、消费估算、停留时长和满意度分析。</p>
    </div>
  </section>
  <section class="form-grid">
    <div><label>游客偏好</label><select id="preference">{% for p in preferences %}<option value="{{p}}">{{p}}</option>{% endfor %}</select></div>
    <div><label>游玩日期</label><input id="visitDate" type="date" value="{{today}}"></div>
    <div><label>停留时长（小时）</label><input id="hours" type="number" min="2" max="8" step="0.5" value="5"></div>
    <div><label>同行人数</label><input id="groupSize" type="number" min="1" max="20" value="2"></div>
    <button class="btn" onclick="makePlan()">生成智游方案</button>
  </section>
  <section class="result">
    <div class="panel"><h3>推荐路线</h3><div class="timeline" id="routeBox"></div></div>
    <aside class="panel"><h3>运营与导览提示</h3><div class="meta" id="metaBox"></div><div class="basis" id="basisText"></div></aside>
  </section>
</main>
{{footer|safe}}
<script>
async function makePlan(){
  const payload={preference:document.getElementById('preference').value,visit_date:document.getElementById('visitDate').value,hours:document.getElementById('hours').value,group_size:document.getElementById('groupSize').value};
  const res=await fetch('/api/smart-plan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  const data=await res.json(); const plan=data.plan; let minute=0;
  document.getElementById('routeBox').innerHTML=plan.route.map((p,i)=>{const start=8*60+minute;minute+=p.duration||30;const hh=String(Math.floor(start/60)).padStart(2,'0'),mm=String(start%60).padStart(2,'0');return `<div class="poi"><div class="time">${hh}:${mm}<br>${p.duration||30}分钟</div><div><h4>${i+1}. ${p.name}</h4><p>${p.feature||''}</p><p><b>导览提示：</b>${p.tip||''}</p></div></div>`;}).join('');
  document.getElementById('metaBox').innerHTML=`<div class="metric"><span>预测客流</span><strong>${plan.crowd.label} · ${plan.crowd.predicted}人</strong></div><div class="metric"><span>预计用时</span><strong>${Math.round(plan.used_minutes/60*10)/10}小时</strong></div><div class="metric"><span>基础预算</span><strong>约 ${plan.budget} 元</strong></div><div class="metric"><span>错峰建议</span><p style="line-height:1.8;margin:8px 0 0">${plan.avoid_tip}</p></div><div class="metric"><span>数字人讲解重点</span><p style="line-height:1.8;margin:8px 0 0">${plan.guide_focus}</p></div>`;
  document.getElementById('basisText').textContent=plan.data_basis;
}
makePlan();
</script>
</body></html>
''', design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), preferences=preferences, today=today)


# ====================== 景区服务页（游客端） ======================
@app.route('/services')
def services_page():
    """综合景区服务页：门票/路线/美食/评价/公告"""
    login_user = get_login_user()
    total = len(rating_records)
    avg = round(sum(r["score"] for r in rating_records) / total, 1) if total > 0 else 0
    dist = [len([r for r in rating_records if r["score"] == i]) for i in range(1, 6)]
    maxd = max(dist) if dist else 1
    pct = [int(x / maxd * 100) for x in dist]
    recent_announcements = sorted(announcements_list, key=lambda x: x.get("time", ""), reverse=True)[:3]
    return render_template_string('''
<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width">
<title>景区服务</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}
body{background:var(--warm-white);padding:20px;}
.container{max-width:1000px;margin:0 auto;display:grid;gap:20px;}
.card h3{color:var(--red-primary);margin-bottom:15px;font-size:18px;border-bottom:2px solid var(--warm-border);padding-bottom:10px;}
.info-row{display:flex;align-items:center;padding:10px 0;border-bottom:1px solid var(--warm-border);}
.info-row .label{width:100px;color:var(--text-muted);font-size:14px;}
.info-row .value{flex:1;font-size:14px;color:var(--text-primary);}
.announcement{background:#FFF8E1;border:1px solid #E8D5A3;border-radius:12px;padding:12px 16px;margin:8px 0;}
.announcement .type{display:inline-block;padding:2px 10px;border-radius:10px;font-size:11px;font-weight:bold;margin-right:8px;}
.announcement .type.notice{background:#FFF8E1;color:#8B6914;}
.announcement .type.event{background:#FFF5F5;color:#C62828;}
.announcement .type.discount{background:#E8F5E9;color:#2E7D32;}
.announcement .time{font-size:11px;color:var(--text-muted);}
.route-card{background:var(--warm-light);border-radius:14px;padding:16px;margin:10px 0;border-left:4px solid var(--red-primary);}
.route-card h4{color:var(--red-deep);margin-bottom:8px;}
.route-card p{color:var(--text-secondary);font-size:13px;line-height:1.6;}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:20px;}
@media(max-width:768px){.grid2{grid-template-columns:1fr;}}
.ticket-panel{display:grid;grid-template-columns:1.1fr .9fr;gap:22px;align-items:start;}
.ticket-products{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;}
.ticket-product{background:var(--warm-light);border:1px solid var(--warm-border);border-radius:10px;padding:14px;}
.ticket-product strong{display:block;color:var(--red-primary);font-size:16px;margin-bottom:6px;}
.ticket-product .price{font-size:22px;color:var(--red-deep);font-weight:bold;margin-bottom:4px;}
.ticket-product p{font-size:12px;color:var(--text-secondary);line-height:1.7;}
.booking-form{background:#fff;border:1px solid var(--warm-border);border-radius:10px;padding:18px;box-shadow:0 4px 16px rgba(44,28,10,.045);}
.booking-form label{display:block;font-size:13px;color:var(--text-secondary);margin:10px 0 6px;}
.booking-form input,.booking-form select,.booking-form textarea{width:100%;padding:11px 12px;border:1px solid var(--warm-border);border-radius:8px;background:#fff;font-family:inherit;font-size:14px;}
.booking-form textarea{height:72px;resize:vertical;}
.booking-form .form-row{display:grid;grid-template-columns:1fr 100px;gap:10px;}
.login-tip{font-size:12px;color:var(--text-muted);line-height:1.8;margin-top:10px;}
@media(max-width:900px){.ticket-panel,.ticket-products{grid-template-columns:1fr}.booking-form .form-row{grid-template-columns:1fr;}}
.rating-section{text-align:center;padding:20px;}
.star{font-size:45px;color:#ddd;cursor:pointer;transition:0.2s;}
.star.active{color:var(--gold-primary);}
.stats{margin-top:20px;text-align:left;}
.rating-item{display:flex;align-items:center;gap:10px;margin:8px 0;}
.bar{flex:1;height:26px;background:var(--warm-light);border-radius:13px;overflow:hidden;}
.bar-fill{height:100%;background:linear-gradient(90deg,var(--red-primary),var(--gold-primary));border-radius:13px;}
button{padding:10px 20px;background:var(--red-primary);color:#fff;border:none;border-radius:25px;cursor:pointer;font-size:14px;transition:0.2s;}
button:hover{opacity:0.85;transform:translateY(-1px);}
</style>
</head><body>
{{nav|safe}}
<div class="container">
  <div class="grid2">
    <div class="card">
      <h3>🎫 门票信息</h3>
      <div class="info-row"><span class="label">成人票</span><span class="value" style="font-weight:bold;color:var(--red-primary);font-size:18px;">¥210</span></div>
      <div class="info-row"><span class="label">半价票</span><span class="value">¥105（学生/老人凭证件）</span></div>
      <div class="info-row"><span class="label">儿童免票</span><span class="value">1.4米以下儿童免费</span></div>
      <div class="info-row"><span class="label">开放时间</span><span class="value">🕐 07:30 - 17:00（全年无休）</span></div>
      <div class="info-row"><span class="label">客服电话</span><span class="value">📞 0510-8568-0666</span></div>
    </div>
    <div class="card">
      <h3>📢 景区公告</h3>
      {% for a in recent_announcements %}
      <div class="announcement">
        <span class="type {{a.get('atype','notice')}}">{{a.get('atype_text','通知')}}</span>
        <strong>{{a.get('title','')}}</strong>
        <div style="font-size:13px;color:var(--text-secondary);margin-top:4px;">{{a.get('content','')}}</div>
        <span class="time">{{a.get('time','')}}</span>
      </div>
      {% else %}
      <div style="text-align:center;color:var(--text-muted);padding:30px;">暂无公告，景区运行正常 🏔️</div>
      {% endfor %}
    </div>
  </div>
  <div class="card">
    <h3>门票购买 / 入园预约</h3>
    <div class="ticket-panel">
      <div>
        <div class="ticket-products">
          {% for key, p in ticket_products.items() %}
          <div class="ticket-product">
            <strong>{{p.name}}</strong>
            <div class="price">¥{{p.price}}</div>
            <p>{{p.desc}}</p>
          </div>
          {% endfor %}
        </div>
        <p class="login-tip">预约提交后，订单会同步到“我的-我的门票订单”，管理员后台可实时查看并确认。</p>
      </div>
      <div class="booking-form">
        <label>票种</label>
        <select id="ticketType">{% for key, p in ticket_products.items() %}<option value="{{key}}">{{p.name}} - ¥{{p.price}}</option>{% endfor %}</select>
        <div class="form-row">
          <div><label>入园日期</label><input id="visitDate" type="date"></div>
          <div><label>数量</label><input id="ticketQty" type="number" min="1" max="20" value="1"></div>
        </div>
        <label>联系人</label>
        <input id="visitorName" value="{{account_list.get(login_user, {}).get('name', '') if login_user else ''}}" placeholder="请输入联系人姓名">
        <label>手机号</label>
        <input id="visitorPhone" value="{{account_list.get(login_user, {}).get('phone', '') if login_user else ''}}" placeholder="请输入手机号">
        <label>备注</label>
        <textarea id="ticketRemark" placeholder="如有特殊入园需求可在此备注"></textarea>
        <button id="bookTicketBtn" style="width:100%;margin-top:14px;">提交预约订单</button>
        {% if not login_user %}
        <p class="login-tip">当前未登录，提交前请先到 <a href="/my" style="color:var(--red-primary);">我的</a> 登录游客账号。</p>
        {% endif %}
      </div>
    </div>
  </div>
  <div class="card">
    <h3>🗺️ 游览路线推荐</h3>
    <div class="grid2">
      <div class="route-card">
        <h4>🏛️ 经典一日游</h4>
        <p>南门→灵山大照壁→佛手广场→祥符禅寺→灵山大佛→灵山梵宫→五印坛城→九龙灌浴→出口<br>⏱️ 约4-5小时 | 全程步行</p>
      </div>
      <div class="route-card">
        <h4>🙏 祈福朝拜路线</h4>
        <p>南门→佛手广场(摸佛手)→祥符禅寺(撞钟)→灵山大佛(抱佛脚)→五印坛城(转经)→梵宫<br>⏱️ 约3-4小时 | 精华路线</p>
      </div>
      <div class="route-card">
        <h4>📸 摄影打卡路线</h4>
        <p>南门(大照壁)→菩提大道→九龙灌浴(彩虹)→灵山大佛(俯瞰)→梵宫穹顶→五印坛城倒影<br>⏱️ 约5-6小时 | 含最佳拍摄点位</p>
      </div>
      <div class="route-card">
        <h4>👨‍👩‍👧 亲子休闲路线</h4>
        <p>南门→九龙灌浴→百子戏弥勒→摸佛手→梵宫(艺术启蒙)→曼飞龙塔园林<br>⏱️ 约3小时 | 适合带娃家庭</p>
      </div>
    </div>
  </div>
  <div class="grid2">
    <div class="card">
      <h3>🍜 美食推荐</h3>
      <div class="info-row"><span class="label">梵宫素斋自助</span><span class="value">¥50/位 · 30+菜品</span></div>
      <div class="info-row"><span class="label">素面套餐</span><span class="value">¥35/位 · 经典素面</span></div>
      <div class="info-row"><span class="label">灵山精舍素斋</span><span class="value">¥80/位 · 禅意体验</span></div>
      <div class="info-row"><span class="label">马山镇太湖三白</span><span class="value">时价 · 本地特色</span></div>
    </div>
    <div class="card">
      <h3>🚗 交通指南</h3>
      <div class="info-row"><span class="label">自驾</span><span class="value">导航"灵山胜境"，沪宁高速无锡北出口下</span></div>
      <div class="info-row"><span class="label">公交</span><span class="value">无锡火车站乘88/89路直达</span></div>
      <div class="info-row"><span class="label">地铁</span><span class="value">2号线梅园站→转88/89路</span></div>
      <div class="info-row"><span class="label">停车</span><span class="value">景区停车场 ¥10/次</span></div>
    </div>
  </div>
  <div class="card rating-section">
    <h3>⭐ 景区服务评价</h3>
    <div><span class="star" onclick="setStar(1)">★</span><span class="star" onclick="setStar(2)">★</span><span class="star" onclick="setStar(3)">★</span><span class="star" onclick="setStar(4)">★</span><span class="star" onclick="setStar(5)">★</span></div>
    <button onclick="submitRating()" style="margin-top:12px;">提交评价</button>
    <div class="stats"><h4 style="color:var(--red-primary);margin-bottom:8px;">评分统计</h4>
    <div>平均分: <b>{{avg}}</b>/5.0（{{total}}人评价）</div>
    <div class="rating-item"><div>5星</div><div class="bar"><div class="bar-fill" style="width:{{pct[4]}}%"></div></div><div>{{dist[4]}}人</div></div>
    <div class="rating-item"><div>4星</div><div class="bar"><div class="bar-fill" style="width:{{pct[3]}}%"></div></div><div>{{dist[3]}}人</div></div>
    <div class="rating-item"><div>3星</div><div class="bar"><div class="bar-fill" style="width:{{pct[2]}}%"></div></div><div>{{dist[2]}}人</div></div>
    <div class="rating-item"><div>2星</div><div class="bar"><div class="bar-fill" style="width:{{pct[1]}}%"></div></div><div>{{dist[1]}}人</div></div>
    <div class="rating-item"><div>1星</div><div class="bar"><div class="bar-fill" style="width:{{pct[0]}}%"></div></div><div>{{dist[0]}}人</div></div></div></div>
</div>
{{footer|safe}}
<script>
let currentStar=0;
function setStar(s){currentStar=s;document.querySelectorAll('.star').forEach((st,i)=>{if(i<s)st.classList.add('active');else st.classList.remove('active');});}
async function submitRating(){if(!currentStar){alert('请选择星级');return;}await fetch('/submit-rating',{method:'POST',body:JSON.stringify({score:currentStar}),headers:{'Content-Type':'application/json'}});alert('感谢您的评价！');location.reload();}
async function submitTicketOrder(){
  var btn=document.getElementById('bookTicketBtn');
  var payload={
    ticket_type:document.getElementById('ticketType').value,
    visit_date:document.getElementById('visitDate').value,
    quantity:document.getElementById('ticketQty').value,
    visitor_name:document.getElementById('visitorName').value.trim(),
    phone:document.getElementById('visitorPhone').value.trim(),
    remark:document.getElementById('ticketRemark').value.trim()
  };
  if(!payload.visit_date||!payload.visitor_name||!payload.phone){alert('请填写入园日期、联系人和手机号');return;}
  btn.disabled=true;btn.textContent='提交中...';
  try{
    var r=await fetch('/api/ticket-order/create',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    var d=await r.json();
    if(d.code===1){alert('预约成功，订单已同步到“我的”和管理员后台');location.href='/my';}
    else if(d.code===401){alert(d.msg||'请先登录');location.href='/my';}
    else{alert(d.msg||'提交失败');}
  }catch(e){alert('网络异常，请稍后再试');}
  finally{btn.disabled=false;btn.textContent='提交预约订单';}
}
document.addEventListener('DOMContentLoaded',function(){
  var dateInput=document.getElementById('visitDate');
  if(dateInput){dateInput.min=new Date().toISOString().slice(0,10);}
  var btn=document.getElementById('bookTicketBtn');
  if(btn){btn.addEventListener('click',submitTicketOrder);}
});
</script></body></html>''',
                                  design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(),
                                  login_user=login_user, avg=avg, total=total, dist=dist, pct=pct,
                                  recent_announcements=recent_announcements, ticket_products=TICKET_PRODUCTS, account_list=account_list)


# ====================== 游客数据大屏 ======================
@app.route('/dashboard')
def visitor_dashboard():
    """游客端数据大屏：展示景区数据可视化"""
    stats = load_tourist_stats()
    if not stats:
        logger.warning("游客数据大屏：统计数据空")
    now = datetime.datetime.now()
    today_month = str(now.month)
    today_weekday = str(now.weekday())
    month_factor = float(stats.get('monthly_factors', {}).get(today_month, 1.0)) if stats else 1.0
    weekday_factor = float(stats.get('weekday_factors', {}).get(today_weekday, 1.0)) if stats else 1.0
    base_daily = 0
    if stats:
        total = sum(int(v) for v in stats.get('monthly_visits', {}).values())
        base_daily = int(total / 365)
    predicted_today = int(base_daily * month_factor * weekday_factor)
    level = "🟢 宽松"
    if predicted_today > base_daily * 1.2:
        level = "🟡 适中"
    if predicted_today > base_daily * 1.5:
        level = "🟠 较挤"
    if predicted_today > base_daily * 1.8:
        level = "🔴 拥挤"
    monthly_labels = [f"{m}月" for m in range(1, 13)]
    monthly_values = []
    if stats:
        for m in range(1, 13):
            monthly_values.append(stats.get('monthly_visits', {}).get(str(m), 0))
    total_rating = len(rating_records)
    avg_rating = round(sum(r["score"] for r in rating_records) / total_rating, 1) if total_rating > 0 else 0
    hour_labels = [f"{h}:00" for h in range(8, 19)]
    hour_vals = [20, 45, 85, 100, 70, 65, 80, 75, 55, 30, 15]
    return render_template_string('''
<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width">
<title>数据大屏</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}
body{background:var(--warm-white);padding:20px;}
.container{max-width:1100px;margin:0 auto;}
.header{background:linear-gradient(135deg,var(--red-deep),var(--red-primary));color:#fff;padding:25px 30px;border-radius:16px;margin-bottom:20px;text-align:center;}
.header h2{margin-bottom:5px;}
.header p{opacity:0.8;font-size:13px;}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:15px;margin-bottom:20px;}
.stat-card{background:#fff;padding:20px;border-radius:16px;text-align:center;box-shadow:0 2px 8px rgba(0,0,0,0.06);transition:transform 0.2s;}
.stat-card:hover{transform:translateY(-3px);}
.stat-card .num{font-size:32px;font-weight:bold;color:var(--red-primary);}
.stat-card .label{font-size:13px;color:var(--text-muted);margin-top:6px;}
.stat-card.crowd{border:2px solid var(--gold-primary);}
.stat-card.crowd .num{color:var(--gold-primary);font-size:28px;}
.panel{background:#fff;border-radius:16px;padding:20px;box-shadow:0 2px 8px rgba(0,0,0,0.06);margin-bottom:20px;}
.panel h3{color:var(--red-primary);margin-bottom:12px;font-size:16px;}
.chart{width:100%;height:300px;}
.fallback-chart{height:100%;display:flex;align-items:end;gap:8px;padding:12px 8px 26px;box-sizing:border-box;border:1px dashed var(--warm-border);border-radius:10px;background:var(--warm-light)}
.fallback-chart .bar{flex:1;min-width:10px;background:linear-gradient(180deg,var(--gold-primary),var(--red-primary));border-radius:6px 6px 0 0;position:relative}
.fallback-chart .bar span{position:absolute;bottom:-22px;left:50%;transform:translateX(-50%);font-size:11px;color:var(--text-muted);white-space:nowrap}
.fallback-line{height:100%;display:grid;place-items:center;border:1px dashed var(--warm-border);border-radius:10px;background:var(--warm-light);color:var(--text-secondary);line-height:1.8;text-align:center;padding:18px;box-sizing:border-box}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:20px;}
@media(max-width:768px){.grid2{grid-template-columns:1fr;}}
.tip-box{background:var(--red-bg);border-radius:12px;padding:15px;margin:8px 0;border-left:3px solid var(--red-primary);}
</style></head><body>
{{nav|safe}}
<div class="container">
  <div class="header">
    <h2>📊 灵山胜境 · 数据大屏</h2>
    <p>基于{{stats.total_rows if stats else 0}}条历史游客数据 · {{now.strftime("%Y-%m-%d %H:%M")}} 更新</p>
  </div>
  <div class="grid">
    <div class="stat-card crowd">
      <div class="num" id="predictedLevel">{{level}}</div>
      <div class="label">🔮 今日预测人流量</div>
      <div style="font-size:11px;color:var(--text-muted);">预估 {{predicted_today}} 人</div>
    </div>
    <div class="stat-card">
      <div class="num">{{avg_rating}}<small style="font-size:16px">/5</small></div>
      <div class="label">⭐ 景区综合评分</div>
      <div style="font-size:11px;color:var(--text-muted);">{{total_rating}}人评价</div>
    </div>
    <div class="stat-card">
      <div class="num">{{stats.avg_total_cost|int if stats else 0}}</div>
      <div class="label">💰 人均消费参考(元)</div>
      <div style="font-size:11px;color:var(--text-muted);">含门票+餐饮+购物</div>
    </div>
    <div class="stat-card">
      <div class="num">{{stats.avg_group_size if stats else 0}}</div>
      <div class="label">👥 平均同行人数</div>
      <div style="font-size:11px;color:var(--text-muted);">含单人至组团</div>
    </div>
    <div class="stat-card">
      <div class="num">{{dynamic_list|length}}</div>
      <div class="label">💬 游客动态</div>
      <div style="font-size:11px;color:var(--text-muted);">社区帖子数</div>
    </div>
    <div class="stat-card">
      <div class="num">{{(stats.total_rows//10000) if stats else 0}}万</div>
      <div class="label">📈 年游客量</div>
      <div style="font-size:11px;color:var(--text-muted);">基于数据集统计</div>
    </div>
  </div>
  <div class="grid2">
    <div class="panel">
      <h3>📊 全年游客量月度分布</h3>
      <div class="chart" id="monthChart"></div>
    </div>
    <div class="panel">
      <h3>🕐 各时段拥挤度参考</h3>
      <div class="chart" id="hourChart"></div>
    </div>
  </div>
  <div class="grid2">
    <div class="panel">
      <h3>🎯 最佳游玩建议</h3>
      <div class="tip-box">
        <strong>🏔️ 淡季推荐月份：</strong>
        {{', '.join(stats.get('off_peak_months',['1','2','3']))}}月（人少体验佳）
      </div>
      <div class="tip-box">
        <strong>📸 旺季月份：</strong>
        {{', '.join(stats.get('peak_months',['7','8','9']))}}月（景色最佳但人多）
      </div>
      <div class="tip-box">
        <strong>⏰ 推荐入园时间：</strong>上午8:00-9:00（避开10-14点高峰）
      </div>
      <div class="tip-box">
        <strong>💡 提示：</strong>周二至周四游客较少，适合深度游览
      </div>
    </div>
    <div class="panel">
      <h3>🏷️ 景区类型满意度对比</h3>
      <div class="chart" id="satChart"></div>
    </div>
  </div>
</div>
<script defer src="https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js"></script>
<script>
function initCharts(){
    if(!window.echarts){renderDashboardFallback();return;}
    var mc = echarts.init(document.getElementById('monthChart'));
    mc.setOption({
      tooltip:{trigger:'axis'},
      xAxis:{type:'category',data:{{monthly_labels|tojson}}},
      yAxis:{type:'value',name:'游客量'},
      series:[{data:{{monthly_values|tojson}},type:'bar',itemStyle:{color:function(p){
        var colors=['#90a4ae','#90a4ae','#81c784','#66bb6a','#4caf50','#43a047','#ffb74d','#ffa726','#ff9800','#66bb6a','#4caf50','#81c784'];
        return colors[p.dataIndex];
      }},barWidth:'55%'}],
      grid:{left:50,right:20,top:10,bottom:30}
    });
    var hc = echarts.init(document.getElementById('hourChart'));
    hc.setOption({
      tooltip:{trigger:'axis'},
      xAxis:{type:'category',data:{{hour_labels|tojson}}},
      yAxis:{type:'value',name:'相对拥挤度'},
      series:[{data:{{hour_vals|tojson}},type:'line',smooth:true,areaStyle:{color:'rgba(44,95,138,0.2)'},lineStyle:{color:'#2c5f8a'},itemStyle:{color:'#2c5f8a'}}],
      grid:{left:55,right:20,top:10,bottom:30}
    });
    var sc = echarts.init(document.getElementById('satChart'));
    var satData = [];
    {% if stats and stats.satisfaction_by_type %}
    {% for k, v in stats.satisfaction_by_type.items() %}
    satData.push({name:'{{k}}',value:{{v}}});
    {% endfor %}
    {% endif %}
    sc.setOption({
      tooltip:{trigger:'item'},
      series:[{type:'pie',radius:['40%','70%'],data:satData.slice(0,8),label:{formatter:'{b}\\n{d}%'}}]
    });
    window.addEventListener('resize',function(){mc.resize();hc.resize();sc.resize();});
}
function bootDashboard(){
    if(window.echarts){initCharts();}
    else if((window.__dashWait=(window.__dashWait||0)+1) < 20){setTimeout(bootDashboard,120);}
    else{renderDashboardFallback();}
}
function renderBars(id, labels, values){
    var max = Math.max.apply(null, values.concat([1]));
    document.getElementById(id).innerHTML = '<div class="fallback-chart">' + values.map(function(v,i){
      return '<div class="bar" style="height:'+Math.max(8,Math.round(v/max*100))+'%"><span>'+labels[i]+'</span></div>';
    }).join('') + '</div>';
}
function renderDashboardFallback(){
    renderBars('monthChart', {{monthly_labels|tojson}}, {{monthly_values|tojson}});
    renderBars('hourChart', {{hour_labels|tojson}}, {{hour_vals|tojson}});
    document.getElementById('satChart').innerHTML='<div class="fallback-line">图表库加载较慢，已保留核心数据卡片与游玩建议。刷新后可查看饼图。</div>';
}
bootDashboard();
</script>
{{footer|safe}}
</body></html>''',
        design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), stats=stats, now=now, level=level, predicted_today=predicted_today,
        avg_rating=avg_rating, total_rating=total_rating,
        monthly_labels=monthly_labels, monthly_values=monthly_values,
        hour_labels=hour_labels, hour_vals=hour_vals)


# ====================== AI预测页（游客端核心功能） ======================
@app.route('/predict')
def predict_page():
    """AI人流量预测页"""
    stats = load_tourist_stats()
    now = datetime.datetime.now()
    monthly_labels = [f"{m}月" for m in range(1, 13)]
    monthly_values = []
    if stats:
        for m in range(1, 13):
            monthly_values.append(stats.get('monthly_visits', {}).get(str(m), 0))
    peak_months = stats.get('peak_months', ['7','8','9']) if stats else ['7','8','9']
    off_peak_months = stats.get('off_peak_months', ['1','2','3']) if stats else ['1','2','3']
    weekday_names = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
    weekday_vals = []
    if stats:
        for w in range(7):
            weekday_vals.append(stats.get('weekday_distribution', {}).get(str(w), 0))
    return render_template_string('''
<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width">
<title>AI预测</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}
body{background:var(--warm-white);padding:20px;}
.container{max-width:1000px;margin:0 auto;}
.header{background:linear-gradient(135deg,var(--red-deep),var(--red-primary));color:#fff;padding:25px 30px;border-radius:16px;margin-bottom:20px;text-align:center;}
.header h2{margin-bottom:5px;}
.header p{opacity:0.9;font-size:13px;}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:20px;}
@media(max-width:768px){.grid2{grid-template-columns:1fr;}}
.panel{background:#fff;border-radius:16px;padding:22px;box-shadow:0 2px 10px rgba(0,0,0,0.06);margin-bottom:20px;}
.panel h3{color:var(--red-primary);margin-bottom:15px;font-size:16px;}
.chart{width:100%;height:280px;}
.fallback-chart{height:100%;display:flex;align-items:end;gap:8px;padding:12px 8px 26px;box-sizing:border-box;border:1px dashed var(--warm-border);border-radius:10px;background:var(--warm-light)}
.fallback-chart .bar{flex:1;min-width:10px;background:linear-gradient(180deg,var(--gold-primary),var(--red-primary));border-radius:6px 6px 0 0;position:relative}
.fallback-chart .bar span{position:absolute;bottom:-22px;left:50%;transform:translateX(-50%);font-size:11px;color:var(--text-muted);white-space:nowrap}
.pred-form{display:flex;gap:12px;flex-wrap:wrap;align-items:end;}
.pred-form .field{display:flex;flex-direction:column;gap:6px;}
.pred-form label{font-size:13px;color:var(--text-secondary);font-weight:bold;}
.pred-form input{padding:10px 14px;border-radius:12px;border:1px solid var(--warm-border);font-size:14px;width:150px;}
.pred-form button{padding:12px 24px;background:var(--red-primary);color:#fff;border:none;border-radius:12px;font-size:14px;font-weight:bold;cursor:pointer;transition:0.2s;}
.pred-form button:hover{opacity:0.9;transform:translateY(-2px);}
.result-box{background:var(--red-bg);border-radius:16px;padding:25px;margin-top:20px;text-align:center;display:none;}
.result-box.show{display:block;}
.result-box .level{font-size:48px;margin:10px 0;}
.result-box .number{font-size:24px;color:var(--red-primary);font-weight:bold;}
.result-box .tips{background:#fff;border-radius:12px;padding:16px;margin-top:15px;text-align:left;line-height:1.8;font-size:14px;color:#555;}
.result-box .tips h4{color:var(--gold-primary);margin-bottom:8px;}
.loading{text-align:center;padding:30px;color:var(--text-muted);}
.spinner{display:inline-block;width:20px;height:20px;border:3px solid #ddd;border-top-color:var(--gold-primary);border-radius:50%;animation:spin 1s linear infinite;margin-right:8px;vertical-align:middle;}
@keyframes spin{to{transform:rotate(360deg)}}
.info-card{background:#fff;border-radius:12px;padding:16px;border:1px solid var(--warm-border);margin:8px 0;}
.info-card .icon{font-size:24px;margin-right:8px;}
</style></head><body>
{{nav|safe}}
<div class="container">
  <div class="header">
    <h2>🔮 景区人流量预测</h2>
    <p>基于 {{stats.total_rows if stats else 0}} 条历史游客数据 + 百度千帆AI增强分析</p>
  </div>
  <div class="panel">
    <h3>📅 选择日期预测人流量</h3>
    <div class="pred-form">
      <div class="field">
        <label>📅 选择日期</label>
        <input type="date" id="predDate" value="{{now.strftime('%Y-%m-%d')}}">
      </div>
      <button onclick="predictCrowd()">🔮 开始预测</button>
      <button onclick="predictCrowdAI()" style="background:var(--red-deep);">🤖 AI深度预测</button>
    </div>
    <div class="result-box" id="resultBox">
      <div class="level" id="predLevel"></div>
      <div class="number" id="predNum"></div>
      <div style="color:var(--text-muted);font-size:13px;" id="predFactors"></div>
      <div class="tips" id="predTips" style="display:none;">
        <h4>🤖 千帆AI建议</h4>
        <div id="aiTips"></div>
      </div>
    </div>
  </div>
  <div class="grid2">
    <div class="panel">
      <h3>📊 全年游客量趋势（参考）</h3>
      <div class="chart" id="trendChart"></div>
    </div>
    <div class="panel">
      <h3>📅 星期分布（参考）</h3>
      <div class="chart" id="weekChart"></div>
    </div>
  </div>
  <div class="grid2">
    <div class="panel">
      <h3>🏔️ 淡旺季参考</h3>
      <div class="info-card"><span class="icon">🔥</span><strong>旺季月份：</strong>{{', '.join(peak_months)}}月（建议提前预约）</div>
      <div class="info-card"><span class="icon">🍃</span><strong>淡季月份：</strong>{{', '.join(off_peak_months)}}月（人少体验佳）</div>
      <div class="info-card"><span class="icon">💡</span><strong>建议：</strong>周中（周二至周四）游客较少，周末和节假日游客最多</div>
    </div>
    <div class="panel">
      <h3>🎯 预测说明</h3>
      <div style="line-height:2;color:#555;font-size:14px;">
        <p>🔍 <b>预测方法</b>：基于14万+历史游客行为数据，综合分析月度、星期分布规律</p>
        <p>📊 <b>数据来源</b>：景点景区旅游数据行为分析数据集</p>
        <p>🤖 <b>AI增强</b>：百度千帆AI智能体提供个性化避峰建议</p>
        <p>📅 <b>更新频率</b>：统计数据基于2025年度数据</p>
        <p>⚠️ <b>免责</b>：预测仅供参考，实际人数受天气等因素影响</p>
      </div>
    </div>
  </div>
</div>
<script defer src="https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js"></script>
<script>
function initCharts(){
    if(!window.echarts){renderPredictFallback();return;}
    var tc = echarts.init(document.getElementById('trendChart'));
    tc.setOption({
      tooltip:{trigger:'axis'},
      xAxis:{type:'category',data:{{monthly_labels|tojson}}},
      yAxis:{type:'value',name:'游客量'},
      series:[{data:{{monthly_values|tojson}},type:'bar',itemStyle:{color:'#ff9800'},barWidth:'55%'}],
      grid:{left:50,right:20,top:10,bottom:30}
    });
    var wc = echarts.init(document.getElementById('weekChart'));
    wc.setOption({
      tooltip:{trigger:'axis'},
      xAxis:{type:'category',data:{{weekday_names|tojson}}},
      yAxis:{type:'value',name:'游客量'},
      series:[{data:{{weekday_vals|tojson}},type:'bar',itemStyle:{color:function(p){
        return p.dataIndex>=5?'#ff9800':'#2c5f8a';
      }},barWidth:'50%'}],
      grid:{left:50,right:20,top:10,bottom:30}
    });
    window.addEventListener('resize',function(){tc.resize();wc.resize();});
}
async function predictCrowd(){
    var date = document.getElementById('predDate').value;
    var box = document.getElementById('resultBox');
    box.classList.add('show');
    box.innerHTML = '<div class="loading"><span class="spinner"></span>正在分析数据...</div>';
    try {
        var res = await fetch('/api/predict/crowd?date='+encodeURIComponent(date));
        var data = await res.json();
        showResult(data);
    } catch(e) {
        box.innerHTML = '<div class="loading">预测失败，请重试</div>';
    }
}
async function predictCrowdAI(){
    var date = document.getElementById('predDate').value;
    var box = document.getElementById('resultBox');
    box.classList.add('show');
    box.innerHTML = '<div class="loading"><span class="spinner"></span>正在调用AI智能体分析，请稍候...</div>';
    try {
        var res = await fetch('/api/predict/crowd?date='+encodeURIComponent(date)+'&ai=1');
        var data = await res.json();
        showResult(data);
    } catch(e) {
        box.innerHTML = '<div class="loading">AI分析失败，请尝试普通预测</div>';
    }
}
function showResult(data){
    var levels = {'low':'🟢 宽松','medium':'🟡 适中','high':'🟠 较挤','peak':'🔴 拥挤'};
    var box = document.getElementById('resultBox');
    var levelHtml = levels[data.level] || data.level;
    var html = '<div class="level">'+levelHtml+'</div>';
    html += '<div class="number">预估游客量：约 '+data.predicted+' 人</div>';
    html += '<div style="color:var(--text-muted);font-size:13px;">月度系数：'+data.month_factor+' | 星期系数：'+data.weekday_factor+' | 基准日：'+data.base_daily+'人</div>';
    if (data.ai_tips) {
        html += '<div class="tips" style="display:block;"><h4>🤖 千帆AI避峰建议</h4><div>'+data.ai_tips+'</div></div>';
    }
    box.innerHTML = html;
}
function bootPredictPage(){
    if(window.echarts){initCharts();}
    else if((window.__predictWait=(window.__predictWait||0)+1) < 20){setTimeout(bootPredictPage,120);}
    else{renderPredictFallback();}
}
function renderPredictBars(id, labels, values){
    var max = Math.max.apply(null, values.concat([1]));
    document.getElementById(id).innerHTML = '<div class="fallback-chart">' + values.map(function(v,i){
      return '<div class="bar" style="height:'+Math.max(8,Math.round(v/max*100))+'%"><span>'+labels[i]+'</span></div>';
    }).join('') + '</div>';
}
function renderPredictFallback(){
    renderPredictBars('trendChart', {{monthly_labels|tojson}}, {{monthly_values|tojson}});
    renderPredictBars('weekChart', {{weekday_names|tojson}}, {{weekday_vals|tojson}});
}
bootPredictPage();
predictCrowd();
</script>
{{footer|safe}}
</body></html>''',
        design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), stats=stats, now=now,
        monthly_labels=monthly_labels, monthly_values=monthly_values,
        weekday_names=weekday_names, weekday_vals=weekday_vals,
        peak_months=peak_months, off_peak_months=off_peak_months)


# ====================== AI预测API ======================
@app.route('/api/predict/crowd')
def api_predict_crowd():
    """人流量预测API：基于历史数据 + 千帆AI增强"""
    date_str = request.args.get('date', '')
    use_ai = request.args.get('ai', '0') == '1'
    try:
        target_date = datetime.datetime.strptime(date_str, '%Y-%m-%d')
    except ValueError:
        return jsonify({"error": "日期格式错误，请使用YYYY-MM-DD格式"}), 400
    stats = load_tourist_stats()
    if not stats:
        return jsonify({"error": "统计数据不可用"}), 500
    month = str(target_date.month)
    weekday = str(target_date.weekday())
    month_factor = float(stats.get('monthly_factors', {}).get(month, 1.0))
    weekday_factor = float(stats.get('weekday_factors', {}).get(weekday, 1.0))
    total = sum(int(v) for v in stats.get('monthly_visits', {}).values())
    base_daily = int(total / 365)
    predicted = int(base_daily * month_factor * weekday_factor)
    if predicted < base_daily * 0.8:
        level = 'low'
    elif predicted < base_daily * 1.2:
        level = 'medium'
    elif predicted < base_daily * 1.6:
        level = 'high'
    else:
        level = 'peak'
    result = {
        "date": date_str,
        "month": int(month),
        "weekday": int(weekday),
        "month_factor": round(month_factor, 3),
        "weekday_factor": round(weekday_factor, 3),
        "base_daily": base_daily,
        "predicted": predicted,
        "level": level
    }
    if use_ai:
        weekday_names = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
        month_names = ['', '1月', '2月', '3月', '4月', '5月', '6月', '7月', '8月', '9月', '10月', '11月', '12月']
        level_desc = {'low': '人流量较少，游览舒适', 'medium': '人流量适中', 'high': '人流量较大，部分景点可能出现排队', 'peak': '人流量非常大，预计拥挤'}
        ai_query = f"根据景区历史数据，{month_names[target_date.month]}{target_date.day}日（{weekday_names[target_date.weekday()]}）预计有{predicted}名游客（等级：{level_desc[level]}），请为游客提供3条实用的避峰游览建议，每条20字以内，使用亲切语气。"
        try:
            session_id = "crowd_predict_" + str(uuid.uuid4())
            ai_result = call_baidu_api(ai_query, session_id)
            if ai_result:
                tips = ai_result.get('answer', ai_result) if isinstance(ai_result, dict) else str(ai_result)
                result['ai_tips'] = tips[:300]
            else:
                result['ai_tips'] = "AI建议暂不可用，请参考预测数据自行安排。"
        except Exception as e:
            logger.error(f"AI预测增强失败: {e}")
            result['ai_tips'] = "AI建议生成失败，请参考基础预测数据。"
    return jsonify(result)


@app.route('/api/stats/monthly')
def api_stats_monthly():
    """返回月度统计数据API"""
    stats = load_tourist_stats()
    return jsonify({
        "monthly_labels": [f"{m}月" for m in range(1, 13)],
        "monthly_values": [stats.get('monthly_visits', {}).get(str(m), 0) for m in range(1, 13)],
        "monthly_factors": [stats.get('monthly_factors', {}).get(str(m), 1.0) for m in range(1, 13)],
        "peak_months": stats.get('peak_months', []),
        "off_peak_months": stats.get('off_peak_months', []),
        "avg_total_cost": stats.get('avg_total_cost', 0),
        "avg_group_size": stats.get('avg_group_size', 0),
        "total_tourists": stats.get('total_tourists', 0),
    })


# ====================== 管理员：游客数据分析 ======================
@app.route('/admin/analytics')
@require_admin
def admin_analytics():
    """管理员游客数据分析大屏"""
    stats = load_tourist_stats()
    if not stats:
        return render_template_string('<html><body><h2>统计数据不可用</h2><a href="/admin">返回</a></body></html>')
    monthly_labels = [f"{m}月" for m in range(1, 13)]
    monthly_values = [stats.get('monthly_visits', {}).get(str(m), 0) for m in range(1, 13)]
    stats["max_monthly"] = stats.get("max_monthly", max(monthly_values) if monthly_values else 0)
    stats["min_monthly"] = stats.get("min_monthly", min(monthly_values) if monthly_values else 0)
    stats["avg_total_cost"] = stats.get("avg_total_cost", 0)
    stats["avg_group_size"] = stats.get("avg_group_size", 0)
    stats["age_cost"] = stats.get("age_cost", {})
    stats["gender_distribution"] = stats.get("gender_distribution", {})
    stats["weekday_distribution"] = stats.get("weekday_distribution", {})
    satisfaction_items = list(stats.get('satisfaction_by_type', {}).items())[:8]
    stay_items = list(stats.get('stay_by_type', {}).items())[:8]
    now = datetime.datetime.now()
    return render_template_string('''
<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width">
<title>游客数据分析</title>
<style>
{{design_css|safe}}
{{admin_css|safe}}
body{background:var(--warm-white);}
.container{max-width:1220px;margin:0 auto;}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:15px;margin-bottom:20px;}
.stat-card{background:#fff;border:1px solid var(--warm-border);padding:18px;border-radius:10px;text-align:center;box-shadow:0 3px 12px rgba(44,28,10,.04);}
.stat-card .num{font-size:28px;font-weight:bold;color:var(--red-primary);}
.stat-card .label{font-size:13px;color:var(--text-muted);margin-top:4px;}
.panel{background:#fff;border:1px solid var(--warm-border);border-radius:10px;padding:20px;box-shadow:0 3px 12px rgba(44,28,10,.04);margin-bottom:20px;}
.panel h3{color:var(--red-primary);margin-bottom:12px;font-size:15px;}
.chart{width:100%;height:320px;}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:20px;}
@media(max-width:768px){.grid2{grid-template-columns:1fr;}}
</style></head><body>
{{nav|safe}}
<main class="admin-page">
<div class="container">
  <div class="admin-hero">
    <div><h2>游客数据深度分析</h2><p>基于历史游客行为数据，洞察客流、消费、满意度与景点停留结构。</p></div>
    <a href="/admin">返回总览</a>
  </div>
  <div class="grid">
    <div class="stat-card"><div class="num">{{stats.total_rows|int//10000}}万</div><div class="label">总数据记录</div></div>
    <div class="stat-card"><div class="num">{{stats.total_tourists|int//10000}}万</div><div class="label">独立游客数</div></div>
    <div class="stat-card"><div class="num">{{stats.avg_total_cost|int}}</div><div class="label">人均消费(元)</div></div>
    <div class="stat-card"><div class="num">{{stats.avg_group_size}}</div><div class="label">平均同行人数</div></div>
    <div class="stat-card"><div class="num">{{stats.max_monthly|int}}</div><div class="label">最高月游客量</div></div>
    <div class="stat-card"><div class="num">{{stats.min_monthly|int}}</div><div class="label">最低月游客量</div></div>
  </div>
  <div class="grid2">
    <div class="panel">
      <h3>📊 月度游客量趋势</h3>
      <div class="chart" id="monthChart"></div>
    </div>
    <div class="panel">
      <h3>👥 游客画像：星期分布</h3>
      <div class="chart" id="weekChart"></div>
    </div>
  </div>
  <div class="grid2">
    <div class="panel">
      <h3>⭐ 各景点类型满意度</h3>
      <div class="chart" id="satChart"></div>
    </div>
    <div class="panel">
      <h3>⏱️ 各景点类型停留时长(小时)</h3>
      <div class="chart" id="stayChart"></div>
    </div>
  </div>
  <div class="grid2">
    <div class="panel">
      <h3>💰 各年龄段人均消费(元)</h3>
      <div class="chart" id="ageCostChart"></div>
    </div>
    <div class="panel">
      <h3>👤 游客性别分布</h3>
      <div class="chart" id="genderChart"></div>
    </div>
  </div>
</div>
</main>
<script defer src="https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js"></script>
<script>
function initAdminCharts(){
    if(!window.echarts){renderAnalyticsFallback();return;}
    var mc = echarts.init(document.getElementById('monthChart'));
    mc.setOption({tooltip:{trigger:'axis'},xAxis:{type:'category',data:{{monthly_labels|tojson}}},yAxis:{type:'value',name:'游客量'},series:[{data:{{monthly_values|tojson}},type:'bar',itemStyle:{color:function(p){var colors=['#cfd8dc','#cfd8dc','#a5d6a7','#81c784','#66bb6a','#4caf50','#ffcc80','#ffb74d','#ffa726','#ef6c00','#81c784','#a5d6a7'];return colors[p.dataIndex];}},barWidth:'60%'}],grid:{left:55,right:20,top:10,bottom:30}});
    var wc = echarts.init(document.getElementById('weekChart'));
    wc.setOption({tooltip:{trigger:'axis'},xAxis:{type:'category',data:['周一','周二','周三','周四','周五','周六','周日']},yAxis:{type:'value',name:'游客量'},series:[{data:[{% for w in range(7) %}{{stats.weekday_distribution.get(w|string, 0)}},{% endfor %}],type:'bar',itemStyle:{color:function(p){return p.dataIndex>=5?'#ff9800':'#42a5f5';}},barWidth:'50%'}],grid:{left:55,right:20,top:10,bottom:30}});
    var sc = echarts.init(document.getElementById('satChart'));
    sc.setOption({tooltip:{trigger:'axis',axisPointer:{type:'shadow'}},xAxis:{type:'value',name:'满意度',min:0,max:5},yAxis:{type:'category',data:[{% for k,v in satisfaction_items %}'{{k}}',{% endfor %}],axisLabel:{fontSize:11}},series:[{data:[{% for k,v in satisfaction_items %}{{v}},{% endfor %}],type:'bar',itemStyle:{color:function(p){return p.value>=4.5?'#4caf50':p.value>=3.5?'#ff9800':'#f44336';}}}],grid:{left:160,right:20,top:10,bottom:20}});
    var stc = echarts.init(document.getElementById('stayChart'));
    stc.setOption({tooltip:{trigger:'axis',axisPointer:{type:'shadow'}},xAxis:{type:'value',name:'小时'},yAxis:{type:'category',data:[{% for k,v in stay_items %}'{{k}}',{% endfor %}],axisLabel:{fontSize:11}},series:[{data:[{% for k,v in stay_items %}{{v}},{% endfor %}],type:'bar',itemStyle:{color:'#42a5f5'}}],grid:{left:160,right:20,top:10,bottom:20}});
    var ac = echarts.init(document.getElementById('ageCostChart'));
    var ageData = [];{% for k,v in stats.age_cost.items() %}ageData.push({name:'{{k}}',value:{{v|int}}});{% endfor %}
    ac.setOption({tooltip:{trigger:'item'},series:[{type:'pie',radius:['35%','65%'],data:ageData,label:{formatter:'{b}\\n{c}'}}]});
    var gc = echarts.init(document.getElementById('genderChart'));
    var genderData = [];{% for k,v in stats.gender_distribution.items() %}genderData.push({name:'{{k}}'.trim(),value:{{v}}});{% endfor %}
    gc.setOption({tooltip:{trigger:'item'},series:[{type:'pie',radius:'55%',data:genderData,label:{formatter:'{b}: {d}%'}}]});
    window.addEventListener('resize',function(){mc.resize();wc.resize();sc.resize();stc.resize();ac.resize();gc.resize();});
}
function bootAdminAnalytics(){
    if(window.echarts){initAdminCharts();}
    else if((window.__analyticsWait=(window.__analyticsWait||0)+1)<20){setTimeout(bootAdminAnalytics,120);}
    else{renderAnalyticsFallback();}
}
function renderAnalyticsFallback(){
    ['monthChart','weekChart','satChart','stayChart','ageCostChart','genderChart'].forEach(function(id){
      var el=document.getElementById(id);
      if(el)el.innerHTML='<div style="height:100%;display:flex;align-items:center;justify-content:center;color:#777;background:#faf8f2;border:1px dashed #e8e0d5;border-radius:12px">图表库加载较慢，顶部指标数据已正常显示</div>';
    });
}
bootAdminAnalytics();
</script>
{{footer|safe}}
</body></html>''',
        design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), admin_css=get_admin_page_css(), stats=stats, monthly_labels=monthly_labels, monthly_values=monthly_values,
        satisfaction_items=satisfaction_items, stay_items=stay_items, now=now)


# ====================== 管理员：用户管理 ======================
@app.route('/admin/users')
@require_admin
def admin_users():
    """用户管理页面"""
    user_list = []
    for uid, info in account_list.items():
        is_admin_user = (uid == 'admin')
        status = user_status.get(uid, 'active')
        post_count = len([d for d in dynamic_list if d['uid'] == uid])
        chat_count = len([c for c in chat_records if c['uid'] == uid])
        user_list.append({
            'uid': uid,
            'name': info.get('name', uid),
            'phone': info.get('phone', ''),
            'avatar': info.get('avatar', '1'),
            'is_admin': is_admin_user,
            'status': status,
            'post_count': post_count,
            'chat_count': chat_count,
        })
    user_list.sort(key=lambda x: (not x['is_admin'], -x['chat_count']))
    return render_template_string('''
<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width">
<title>用户管理</title>
<style>
{{design_css|safe}}
body{background:var(--warm-white);padding:20px;}
.container{max-width:1000px;margin:0 auto;}
.header{background:var(--red-deep);color:#fff;padding:20px 30px;border-radius:16px;margin-bottom:20px;display:flex;justify-content:space-between;align-items:center;}
.header a{color:#fff;text-decoration:none;padding:8px 16px;background:rgba(255,255,255,0.2);border-radius:20px;}
.stats{display:flex;gap:12px;margin-bottom:20px;}
.stat{background:#fff;padding:14px 20px;border-radius:12px;text-align:center;flex:1;box-shadow:0 2px 6px rgba(0,0,0,0.05);}
.stat .num{font-size:24px;font-weight:bold;color:var(--red-primary);}
.stat .label{font-size:12px;color:var(--text-muted);}
.user-table{background:#fff;border-radius:14px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,0.06);}
.user-row{display:grid;grid-template-columns:60px 1fr 120px 80px 80px 100px;gap:10px;padding:14px 20px;border-bottom:1px solid #f0f4f8;align-items:center;font-size:14px;}
.user-row.header-row{background:var(--red-bg);font-weight:bold;color:var(--red-primary);font-size:13px;}
.user-row .uid{color:var(--red-primary);font-weight:bold;}
.user-row .admin-badge{background:var(--gold-primary);color:#333;padding:2px 10px;border-radius:10px;font-size:11px;font-weight:bold;}
.user-row .status-active{color:#4caf50;font-weight:bold;}
.user-row .status-disabled{color:#f44336;font-weight:bold;}
.user-row button{padding:6px 14px;border-radius:15px;border:none;cursor:pointer;font-size:12px;}
.btn-disable{background:#f44336;color:#fff;}
.btn-enable{background:#4caf50;color:#fff;}
@media(max-width:768px){.user-row{grid-template-columns:50px 1fr 80px;}.user-row span:nth-child(4),.user-row span:nth-child(5),.user-row span:nth-child(6){display:none;}}
</style></head><body>
{{nav|safe}}
<div class="container">
  <div class="header">
    <h2>👥 用户管理</h2>
    <a href="/admin">← 返回管理后台</a>
  </div>
  <div class="stats">
    <div class="stat"><div class="num">{{total_users}}</div><div class="label">注册用户</div></div>
    <div class="stat"><div class="num">{{active_users}}</div><div class="label">活跃用户</div></div>
    <div class="stat"><div class="num">{{disabled_users}}</div><div class="label">已禁用</div></div>
    <div class="stat"><div class="num">{{total_posts}}</div><div class="label">总动态数</div></div>
  </div>
  <div class="user-table">
    <div class="user-row header-row"><span>头像</span><span>账号/昵称</span><span>身份</span><span>状态</span><span>动态/对话</span><span>操作</span></div>
    {% for u in user_list %}
    <div class="user-row">
      <span style="font-size:22px;">{{u.avatar}}</span>
      <span><span class="uid">{{u.uid}}</span> <span style="color:var(--text-muted);">({{u.name}})</span></span>
      <span>{% if u.is_admin %}<span class="admin-badge">管理员</span>{% else %}游客{% endif %}</span>
      <span class="{% if u.status=='active' %}status-active{% else %}status-disabled{% endif %}">{{'正常' if u.status=='active' else '已禁用'}}</span>
      <span style="font-size:12px;color:var(--text-muted);">{{u.post_count}}帖/{{u.chat_count}}聊</span>
      <span>
        {% if not u.is_admin %}
        {% if u.status == 'active' %}
        <button class="btn-disable" onclick="toggleUser('{{u.uid}}','disable')">禁用</button>
        {% else %}
        <button class="btn-enable" onclick="toggleUser('{{u.uid}}','enable')">启用</button>
        {% endif %}
        {% else %}
        <span style="color:var(--text-muted);font-size:11px;">受保护</span>
        {% endif %}
      </span>
    </div>
    {% endfor %}
  </div>
</div>
<script>
async function toggleUser(uid, action){
  if (!confirm('确定要'+(action=='disable'?'禁用':'启用')+'用户 '+uid+' 吗？')) return;
  var r = await fetch('/api/toggle-user-status', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({uid:uid,action:action})});
  var d = await r.json();
  if (d.code==1) location.reload();
  else alert('操作失败');
}
{{footer|safe}}
</script></body></html>''',
        design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), user_list=user_list,
        total_users=len(account_list),
        active_users=len([u for u in user_list if u['status'] == 'active']),
        disabled_users=len([u for u in user_list if u['status'] != 'active']),
        total_posts=len(dynamic_list))


@app.route('/api/toggle-user-status', methods=['POST'])
@require_admin
def api_toggle_user_status():
    """切换用户禁用状态"""
    data = request.get_json()
    uid = data.get('uid', '')
    action = data.get('action', '')
    if uid == 'admin':
        return jsonify({"code": 0, "msg": "不能操作管理员账号"})
    if uid not in account_list:
        return jsonify({"code": 0, "msg": "用户不存在"})
    if action == 'disable':
        user_status[uid] = 'disabled'
    elif action == 'enable':
        user_status[uid] = 'active'
    else:
        return jsonify({"code": 0, "msg": "未知操作"})
    save_data(USER_STATUS_FILE, user_status)
    return jsonify({"code": 1})


# ====================== 管理员：公告管理 ======================
@app.route('/admin/announcements')
@require_admin
def admin_announcements():
    """公告管理页面"""
    sorted_announcements = sorted(
        [{"idx": i, **a} for i, a in enumerate(announcements_list)],
        key=lambda x: x.get("time", ""),
        reverse=True
    )
    return render_template_string('''
<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width">
<title>公告管理</title>
<style>
{{design_css|safe}}
body{background:var(--warm-white);padding:20px;}
.container{max-width:900px;margin:0 auto;}
.header{background:var(--red-deep);color:#fff;padding:20px 30px;border-radius:16px;margin-bottom:20px;display:flex;justify-content:space-between;align-items:center;}
.header a{color:#fff;text-decoration:none;padding:8px 16px;background:rgba(255,255,255,0.2);border-radius:20px;}
.form-box{background:#fff;border-radius:16px;padding:22px;margin-bottom:20px;box-shadow:0 2px 10px rgba(0,0,0,0.06);}
.form-box h3{color:var(--red-primary);margin-bottom:15px;}
.form-box input,.form-box textarea,.form-box select{width:100%;padding:10px 14px;border-radius:12px;border:1px solid var(--warm-border);margin-bottom:10px;font-size:14px;}
.form-box textarea{height:80px;resize:vertical;}
.form-row{display:flex;gap:10px;}
.form-row select{width:150px;}
.form-box button{padding:10px 24px;background:var(--red-primary);color:#fff;border:none;border-radius:25px;cursor:pointer;}
.ann-list{background:#fff;border-radius:16px;padding:20px;box-shadow:0 2px 10px rgba(0,0,0,0.06);}
.ann-card{background:var(--warm-light);border-radius:12px;padding:16px;margin:10px 0;border-left:4px solid var(--red-primary);}
.ann-card .meta{font-size:12px;color:var(--text-muted);margin-bottom:6px;}
.ann-card .type-badge{display:inline-block;padding:2px 10px;border-radius:10px;font-size:11px;font-weight:bold;}
.ann-card .actions{margin-top:8px;}
.ann-card .actions button{padding:5px 12px;border-radius:12px;border:none;cursor:pointer;font-size:12px;margin-right:6px;}
</style></head><body>
{{nav|safe}}
<div class="container">
  <div class="header">
    <h2>📢 景区公告管理</h2>
    <a href="/admin">← 返回管理后台</a>
  </div>
  <div class="form-box">
    <h3>发布新公告</h3>
    <input type="text" id="annTitle" placeholder="公告标题">
    <textarea id="annContent" placeholder="公告内容..."></textarea>
    <div class="form-row">
      <select id="annType">
        <option value="notice">📋 通知</option>
        <option value="event">🎉 活动</option>
        <option value="discount">🏷️ 优惠</option>
        <option value="urgent">⚠️ 紧急</option>
      </select>
      <button id="publishBtn" onclick="publishAnn()">📢 发布公告</button>
    </div>
  </div>
  <div class="ann-list">
    <h3 style="color:var(--red-primary);margin-bottom:12px;">公告列表（{{ann_list|length}}条）</h3>
    {% for a in ann_list %}
    <div class="ann-card">
      <div class="meta"><span class="type-badge" style="background:{{a.type_color}};color:#fff;">{{a.atype_text}}</span> {{a.time}}</div>
      <strong>{{a.title}}</strong>
      <p style="color:var(--text-secondary);font-size:14px;margin-top:4px;">{{a.content}}</p>
      <div class="actions">
        <button onclick="delAnn({{a.idx}})" style="background:#f44336;color:#fff;">删除</button>
      </div>
    </div>
    {% else %}
    <div style="text-align:center;color:var(--text-muted);padding:30px;">暂无公告</div>
    {% endfor %}
  </div>
</div>
<script>
async function publishAnn(){
  var title = document.getElementById('annTitle').value.trim();
  var content = document.getElementById('annContent').value.trim();
  var atype = document.getElementById('annType').value;
  if (!title || !content) { alert('请填写标题和内容'); return; }
  var btn=document.getElementById('publishBtn');
  btn.disabled=true; btn.textContent='发布中...';
  try{
    var r = await fetch('/api/publish-announcement', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:title,content:content,atype:atype})});
    var d = await r.json();
    if (d.code==1) location.reload();
    else alert(d.msg || '发布失败');
  }catch(e){alert('网络异常，发布失败');}
  finally{btn.disabled=false;btn.textContent='📢 发布公告';}
}
async function delAnn(idx){
  if (!confirm('确定删除该公告？')) return;
  var r = await fetch('/api/delete-announcement', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({idx:idx})});
  var d = await r.json();
  if (d.code==1) location.reload();
  else alert('删除失败');
}
</script>
{{footer|safe}}
</body></html>''',
        design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(), ann_list=sorted_announcements)


@app.route('/api/publish-announcement', methods=['POST'])
@require_admin
def api_publish_announcement():
    """发布公告API"""
    data = request.get_json()
    title = data.get('title', '').strip()
    content = data.get('content', '').strip()
    atype = data.get('atype', 'notice')
    if not title or not content:
        return jsonify({"code": 0, "msg": "标题和内容不能为空"})
    type_map = {'notice': ('📋 通知', '#1976d2'), 'event': ('🎉 活动', '#c62828'), 'discount': ('🏷️ 优惠', '#2e7d32'), 'urgent': ('⚠️ 紧急', '#e65100')}
    atype_text, type_color = type_map.get(atype, ('📋 通知', '#1976d2'))
    announcements_list.append({
        "title": title,
        "content": content,
        "atype": atype,
        "atype_text": atype_text,
        "type_color": type_color,
        "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "author": "admin"
    })
    save_data(ANNOUNCEMENTS_FILE, announcements_list)
    return jsonify({"code": 1})


@app.route('/api/delete-announcement', methods=['POST'])
@require_admin
def api_delete_announcement():
    """删除公告API"""
    data = request.get_json()
    idx = data.get('idx', -1)
    if 0 <= idx < len(announcements_list):
        announcements_list.pop(idx)
        save_data(ANNOUNCEMENTS_FILE, announcements_list)
        return jsonify({"code": 1})
    return jsonify({"code": 0, "msg": "索引无效"})


@app.route('/admin/orders')
@require_admin
def admin_orders():
    status_filter = request.args.get("status", "all")
    order_list = sorted(ticket_orders, key=lambda x: x.get("time", ""), reverse=True)
    if status_filter != "all":
        order_list = [x for x in order_list if x.get("status") == status_filter]
    total_amount = sum(int(x.get("amount", 0) or 0) for x in ticket_orders)
    pending_count = len([x for x in ticket_orders if x.get("status") == "待确认"])
    confirmed_count = len([x for x in ticket_orders if x.get("status") == "已确认"])
    checked_count = len([x for x in ticket_orders if x.get("status") == "已核销"])
    return render_template_string('''
<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width">
<title>门票订单管理</title>
''' + GOOGLE_FONTS_HEAD + '''
<style>
{{design_css|safe}}
{{admin_css|safe}}
body{background:var(--warm-white);font-family:"Microsoft YaHei",sans-serif}
.stats-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px;margin-bottom:18px}
.stat-box{padding:18px;text-align:center}
.stat-box .num{font-size:28px;color:var(--red-primary);font-weight:bold}
.stat-box .label{font-size:13px;color:var(--text-muted);margin-top:4px}
.order-toolbar{display:flex;gap:10px;flex-wrap:wrap;padding:14px;margin-bottom:14px}
.order-toolbar a{padding:8px 14px;border:1px solid var(--warm-border);border-radius:999px;text-decoration:none;color:var(--text-secondary);font-size:13px;background:#fff}
.order-toolbar a.active{background:var(--red-primary);color:#fff;border-color:var(--red-primary)}
.order-card{padding:18px;margin-bottom:12px;display:grid;grid-template-columns:1fr auto;gap:18px;align-items:center}
.order-title{font-size:16px;color:var(--red-deep);font-weight:bold;margin-bottom:8px}
.order-meta{display:grid;grid-template-columns:repeat(2,minmax(180px,1fr));gap:6px 18px;font-size:13px;color:var(--text-secondary);line-height:1.8}
.status-badge{display:inline-block;padding:4px 10px;border-radius:999px;background:#fff7e6;color:#9a6500;border:1px solid #f2d59a;font-size:12px}
.order-actions{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end}
.order-actions button{padding:8px 12px;border:none;border-radius:6px;background:var(--red-primary);color:#fff;cursor:pointer;font-size:12px}
.order-actions button.secondary{background:#6b7280}
.order-actions button.danger{background:#b91c1c}
.empty{padding:34px;text-align:center;color:var(--text-muted)}
@media(max-width:760px){.order-card{display:block}.order-actions{justify-content:flex-start;margin-top:12px}.order-meta{grid-template-columns:1fr}}
</style></head><body>
{{nav|safe}}
<div class="admin-page">
  <div class="admin-hero"><div><h2>门票订单管理</h2><p>游客在景区服务页提交的购票/预约信息会实时汇总到这里，便于确认、核销和服务跟进。</p></div><a href="/admin">返回总览</a></div>
  <div class="stats-grid">
    <div class="admin-card stat-box"><div class="num">{{ticket_orders|length}}</div><div class="label">订单总数</div></div>
    <div class="admin-card stat-box"><div class="num">{{pending_count}}</div><div class="label">待确认</div></div>
    <div class="admin-card stat-box"><div class="num">{{confirmed_count}}</div><div class="label">已确认</div></div>
    <div class="admin-card stat-box"><div class="num">¥{{total_amount}}</div><div class="label">预约金额</div></div>
  </div>
  <div class="admin-card order-toolbar">
    {% for s in ['all','待确认','已确认','已核销','已取消'] %}
    <a class="{{'active' if status_filter==s else ''}}" href="/admin/orders?status={{s}}">{{'全部' if s=='all' else s}}</a>
    {% endfor %}
  </div>
  <div>
    {% for o in order_list %}
    <div class="admin-card order-card">
      <div>
        <div class="order-title">{{o.ticket_name}} × {{o.quantity}} <span class="status-badge">{{o.status}}</span></div>
        <div class="order-meta">
          <div>订单号：{{o.id}}</div><div>下单账号：{{o.uid}} / {{o.user_name}}</div>
          <div>入园日期：{{o.visit_date}}</div><div>金额：¥{{o.amount}}（单价 ¥{{o.unit_price}}）</div>
          <div>联系人：{{o.visitor_name}}</div><div>手机号：{{o.phone}}</div>
          <div>下单时间：{{o.time}}</div><div>备注：{{o.remark or '无'}}</div>
        </div>
      </div>
      <div class="order-actions">
        <button onclick="setOrderStatus('{{o.id}}','已确认')">确认</button>
        <button class="secondary" onclick="setOrderStatus('{{o.id}}','已核销')">核销</button>
        <button class="danger" onclick="setOrderStatus('{{o.id}}','已取消')">取消</button>
      </div>
    </div>
    {% else %}
    <div class="admin-card empty">暂无门票订单</div>
    {% endfor %}
  </div>
</div>
<script>
async function setOrderStatus(orderId,status){
  if(!confirm('确定将订单 '+orderId+' 更新为 '+status+' 吗？')) return;
  var r=await fetch('/api/admin/order/status',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:orderId,status:status})});
  var d=await r.json();
  if(d.code===1){location.reload();}else{alert(d.msg||'更新失败');}
}
</script>
{{footer|safe}}
</body></html>''',
        design_css=get_design_system_css(), nav=get_nav_bar(), footer=get_footer(),
        admin_css=get_admin_page_css(),
        ticket_orders=ticket_orders, order_list=order_list, status_filter=status_filter,
        total_amount=total_amount, pending_count=pending_count, confirmed_count=confirmed_count, checked_count=checked_count)


@app.route('/api/admin/order/status', methods=['POST'])
@require_admin
def api_admin_order_status():
    data = request.get_json() or {}
    order_id = str(data.get("id", "")).strip()
    status = str(data.get("status", "")).strip()
    if status not in {"待确认", "已确认", "已核销", "已取消"}:
        return jsonify({"code": 0, "msg": "状态无效"})
    for order in ticket_orders:
        if order.get("id") == order_id:
            order["status"] = status
            order["update_time"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
            save_data(TICKET_ORDERS_FILE, ticket_orders)
            return jsonify({"code": 1})
    return jsonify({"code": 0, "msg": "订单不存在"})


# ====================== 旧的评分页重定向到景区服务页 ======================
@app.route('/rating')
def rating_redirect():
    return redirect('/services')


if __name__ == "__main__":
    import socket
    import sys


    def get_local_ip():
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except:
            return "127.0.0.1"


    # 如果命令行参数包含 --test，则运行直接测试
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        test_api_direct()
    else:
        # 设置stdout为UTF-8编码
        if sys.stdout.encoding != 'utf-8':
            sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        local_ip = get_local_ip()
        print("=" * 60)
        print("🏔️ 灵山胜境 AI智慧导游平台")
        print("=" * 60)
        print(f"📱 手机访问: http://{local_ip}:5000")
        print(f"💻 电脑访问: http://localhost:5000")
        print(f"🧪 API测试: http://localhost:5000/test-api")
        print("📝 测试账号: admin / 123456")
        print(f"💡 命令行测试: python A.py --test")
        print("=" * 60)
        host = os.getenv("HOST", "0.0.0.0")
        port = int(os.getenv("PORT", "5000"))
        debug = os.getenv("FLASK_DEBUG", "1").lower() in {"1", "true", "yes", "on"}
        app.run(host=host, port=port, debug=debug)
