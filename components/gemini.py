"""Gemini quota limits and local token usage, displayed in a half-screen slot."""
import base64
import ctypes
from ctypes import wintypes
import datetime as dt
from functools import lru_cache
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from PIL import Image, ImageDraw

from .common import BLACK, NO_WINDOW, component_canvas, executable, font

API_BASE = 'https://daily-cloudcode-pa.googleapis.com/v1internal'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
AGY_CLIENT_ID = '1071006060591-tmhssin2h21lcre235vtolojh4g403ep.apps.googleusercontent.com'
AGY_CLIENT_SECRET = 'GOCSPX-' + 'K58FWR486LdLJ1mLB8sXC4z6qDAf'
FALLBACK_AGY_VERSION = '1.5.5'
GO_KEYRING_PREFIX = 'go-keyring-base64:'


def agy_command():
    try:
        return executable('agy')
    except RuntimeError:
        if os.name == 'nt':
            fallback = Path(os.environ.get('LOCALAPPDATA', '')) / 'agy' / 'bin' / 'agy.exe'
            if fallback.is_file():
                return [str(fallback)]
        raise


@lru_cache(maxsize=1)
def agy_user_agent():
    version = FALLBACK_AGY_VERSION
    try:
        proc = subprocess.run(agy_command() + ['--version'], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding='utf-8', errors='replace', timeout=5, creationflags=NO_WINDOW)
        if proc.returncode == 0:
            for word in proc.stdout.split():
                clean = word.lstrip('v')
                if '.' in clean and clean[0].isdigit() and all(c.isdigit() or c == '.' for c in clean):
                    version = clean
                    break
    except Exception:
        pass
    return f'epaper-dashboard/1.0 (antigravity/cli/{version})'


def parse_timestamp(value):
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone()


def parse_reset_epoch(value):
    parsed = parse_timestamp(value)
    if parsed is None or parsed.timestamp() <= 0:
        return None
    return parsed.timestamp()


def decode_keyring_json(raw):
    text = (raw or '').strip()
    if not text:
        return None
    if text.startswith(GO_KEYRING_PREFIX):
        text = base64.b64decode(text[len(GO_KEYRING_PREFIX):]).decode('utf-8')
    data = json.loads(text)
    return data if isinstance(data, dict) else None


def read_wincred(target_name):
    class FILETIME(ctypes.Structure):
        _fields_ = [('dwLowDateTime', wintypes.DWORD), ('dwHighDateTime', wintypes.DWORD)]

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ('Flags', wintypes.DWORD),
            ('Type', wintypes.DWORD),
            ('TargetName', wintypes.LPWSTR),
            ('Comment', wintypes.LPWSTR),
            ('LastWritten', FILETIME),
            ('CredentialBlobSize', wintypes.DWORD),
            ('CredentialBlob', ctypes.POINTER(ctypes.c_ubyte)),
            ('Persist', wintypes.DWORD),
            ('AttributeCount', wintypes.DWORD),
            ('Attributes', ctypes.c_void_p),
            ('TargetAlias', wintypes.LPWSTR),
            ('UserName', wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL('Advapi32.dll', use_last_error=True)
    cred_read = advapi32.CredReadW
    cred_read.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                          ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
    cred_read.restype = wintypes.BOOL
    cred_free = advapi32.CredFree
    cred_free.argtypes = [ctypes.c_void_p]
    cred_free.restype = None

    cred_ptr = ctypes.POINTER(CREDENTIALW)()
    if not cred_read(target_name, 1, 0, ctypes.byref(cred_ptr)):
        return None
    try:
        cred = cred_ptr.contents
        if not cred.CredentialBlob or cred.CredentialBlobSize == 0:
            return None
        raw = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        return raw.decode('utf-8')
    finally:
        cred_free(cred_ptr)


def iter_agy_credentials():
    """Yield stored OAuth token dicts from system keychain (agy) and cc-switch."""
    try:
        raw = None
        if os.name == 'nt':
            raw = read_wincred('gemini:antigravity')
        elif sys.platform == 'darwin':
            p = subprocess.run(['/usr/bin/security', 'find-generic-password', '-s', 'gemini', '-a', 'antigravity', '-w'],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
            if p.returncode == 0:
                raw = p.stdout
        else:
            p = subprocess.run(['secret-tool', 'lookup', 'service', 'gemini', 'username', 'antigravity'],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
            if p.returncode == 0:
                raw = p.stdout
        doc = decode_keyring_json(raw)
        if isinstance(doc, dict) and isinstance(doc.get('token'), dict):
            yield doc['token']
    except Exception:
        pass

    cc_accounts = Path.home() / '.cc-switch' / 'agy_accounts.json'
    try:
        if cc_accounts.is_file():
            data = json.loads(cc_accounts.read_text(encoding='utf-8'))
            accounts = data.get('accounts')
            items = accounts.values() if isinstance(accounts, dict) else accounts if isinstance(accounts, list) else ()
            for item in items:
                tok = ((item.get('credential') or {}).get('token') if isinstance(item, dict) else None)
                if isinstance(tok, dict):
                    yield tok
    except Exception:
        pass


def http_request_json(url, data_bytes, headers, timeout=12):
    last_exc = None
    for attempt in range(3):
        req = urllib.request.Request(url, data=data_bytes, headers={**headers, 'Connection': 'close'})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode('utf-8', errors='replace')
                return resp.status, json.loads(body) if body.strip() else {}
        except urllib.error.HTTPError as e:
            body = e.read().decode('utf-8', errors='replace')
            try:
                parsed = json.loads(body) if body.strip() else {}
            except ValueError:
                parsed = {'error': {'message': body[:200]}}
            return e.code, parsed
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, ValueError) as e:
            last_exc = e
            if attempt < 2:
                time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f'网络请求失败：{last_exc}')


def refresh_access_token(refresh_token):
    form = urllib.parse.urlencode({
        'client_id': AGY_CLIENT_ID,
        'client_secret': AGY_CLIENT_SECRET,
        'refresh_token': refresh_token,
        'grant_type': 'refresh_token',
    }).encode('utf-8')
    status, payload = http_request_json(
        TOKEN_URL, form, {'Content-Type': 'application/x-www-form-urlencoded'}, timeout=12
    )
    if status != 200 or not payload.get('access_token'):
        msg = (payload.get('error_description') or payload.get('error') or f'HTTP {status}')
        raise RuntimeError(f'刷新 Gemini 令牌失败：{msg}')
    return payload['access_token']


def token_needs_refresh(token_dict):
    access = token_dict.get('access_token')
    if not access:
        return True
    expiry = parse_timestamp(token_dict.get('expiry'))
    if expiry is not None:
        return expiry.timestamp() <= time.time() + 60
    expiry_ms = token_dict.get('expiry_date')
    if isinstance(expiry_ms, (int, float)):
        return expiry_ms / 1000 <= time.time() + 60
    return False


def parse_buckets_to_limits(groups):
    limits = {}
    gemini_groups = [g for g in (groups or [])
                     if 'gemini' in str(g.get('name') or g.get('displayName') or '').lower()]
    target_groups = gemini_groups or list(groups or [])
    for group in target_groups:
        for bucket in group.get('buckets') or []:
            bucket_id = str(bucket.get('id') or bucket.get('bucketId') or '').lower()
            window = str(bucket.get('window') or '').lower()
            name = str(bucket.get('name') or '').lower()
            fraction = bucket.get('remaining_fraction')
            if not isinstance(fraction, (int, float)):
                fraction = bucket.get('remainingFraction')
            remaining = max(0, min(100, round(fraction * 100))) if isinstance(fraction, (int, float)) else None
            reset_raw = bucket.get('reset_time') or bucket.get('resetTime')
            entry = {'remaining': remaining, 'resetsAt': parse_reset_epoch(reset_raw)}
            if bucket_id == 'gemini-5h' or (
                'primary' not in limits and not bucket_id.startswith('3p-')
                and (window == '5h' or 'five hour' in name)
            ):
                limits['primary'] = {**entry, 'label': '5小时剩余'}
            elif bucket_id == 'gemini-weekly' or (
                'secondary' not in limits and not bucket_id.startswith('3p-') and 'argon' not in bucket_id
                and (window == 'weekly' or 'weekly' in name)
            ):
                limits['secondary'] = {**entry, 'label': '每周剩余'}
    return limits


def extract_project_id(lca_payload):
    proj = lca_payload.get('cloudaicompanionProject')
    if isinstance(proj, str) and proj.strip():
        return proj.strip()
    if isinstance(proj, dict):
        for key in ('id', 'projectId'):
            val = proj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def extract_ineligible_reason(lca_payload):
    if lca_payload.get('gcpManaged') is True:
        return None
    allowed = {t.get('id') for t in (lca_payload.get('allowedTiers') or []) if isinstance(t, dict)}
    ineligible = [t for t in (lca_payload.get('ineligibleTiers') or []) if isinstance(t, dict)]
    if 'free-tier' not in allowed:
        for tier in ineligible:
            if tier.get('tierId') == 'free-tier' and str(tier.get('reasonMessage') or '').strip():
                return str(tier['reasonMessage']).strip()
    if lca_payload.get('currentTier'):
        return None
    for tier in ineligible:
        if str(tier.get('reasonMessage') or '').strip():
            return str(tier['reasonMessage']).strip()
    return None


def fetch_quota_with_token(token_dict):
    refresh_tok = token_dict.get('refresh_token')
    access_tok = None if token_needs_refresh(token_dict) else token_dict.get('access_token')
    if not access_tok:
        if not refresh_tok:
            raise RuntimeError('凭据缺少有效令牌')
        access_tok = refresh_access_token(refresh_tok)

    def api_post(method, body, token):
        return http_request_json(
            f'{API_BASE}:{method}',
            json.dumps(body).encode('utf-8'),
            {
                'Authorization': f'Bearer {token}',
                'Content-Type': 'application/json',
                'User-Agent': agy_user_agent(),
            },
            timeout=12,
        )

    status, lca = api_post('loadCodeAssist', {'metadata': {'ideType': 'ANTIGRAVITY'}}, access_tok)
    if status == 401 and refresh_tok:
        access_tok = refresh_access_token(refresh_tok)
        status, lca = api_post('loadCodeAssist', {'metadata': {'ideType': 'ANTIGRAVITY'}}, access_tok)
    if status == 401:
        raise RuntimeError('Antigravity 登录已过期（401），请重新登录 agy')

    project = None
    if 200 <= status < 300 and isinstance(lca, dict):
        reason = extract_ineligible_reason(lca)
        if reason:
            raise RuntimeError(reason)
        project = extract_project_id(lca)

    q_status, quota = api_post('retrieveUserQuotaSummary', {'project': project} if project else {}, access_tok)
    if q_status == 401 and refresh_tok:
        access_tok = refresh_access_token(refresh_tok)
        q_status, quota = api_post('retrieveUserQuotaSummary', {'project': project} if project else {}, access_tok)
    if not (200 <= q_status < 300):
        err_msg = ((quota.get('error') or {}).get('message') if isinstance(quota, dict) else '') or f'HTTP {q_status}'
        raise RuntimeError(f'Gemini 额度查询失败：{err_msg}')
    limits = parse_buckets_to_limits(quota.get('groups') if isinstance(quota, dict) else None)
    if not limits:
        raise RuntimeError('Gemini 额度返回为空')
    return limits


def parse_usage_payload(stdout):
    text = (stdout or '').strip()
    if not text:
        raise RuntimeError('agy /usage 未返回数据')
    payload = None
    for candidate in (text, *(line.strip() for line in reversed(text.splitlines()) if line.strip().startswith('{'))):
        try:
            payload = json.loads(candidate)
            break
        except ValueError:
            continue
    limits = {}
    if isinstance(payload, dict):
        groups = ((payload.get('command') or {}).get('data') or {}).get('groups') or []
        limits = parse_buckets_to_limits(groups)
        if not limits and isinstance(payload.get('response'), str):
            text = payload['response']
    if not limits:
        for line in text.splitlines():
            parts = line.split('\t')
            if len(parts) >= 4 and 'gemini' in parts[0].lower():
                name = parts[1].lower()
                pct = parts[2].strip().rstrip('%')
                remaining = max(0, min(100, round(float(pct)))) if pct.replace('.', '', 1).isdigit() else None
                entry = {'remaining': remaining, 'resetsAt': parse_reset_epoch(parts[3].strip())}
                if 'five hour' in name or '5' in name:
                    limits['primary'] = {**entry, 'label': '5小时剩余'}
                elif 'weekly' in name:
                    limits['secondary'] = {**entry, 'label': '每周剩余'}
    if not limits:
        raise RuntimeError('未解析到 Gemini 额度信息，请确认 agy 已登录')
    return limits


def fetch_quota_via_cli():
    env = os.environ.copy()
    proxies = urllib.request.getproxies()
    for scheme in ('http', 'https'):
        proxy = proxies.get(scheme)
        if proxy and not env.get(f'{scheme.upper()}_PROXY') and not env.get(f'{scheme}_proxy'):
            env[f'{scheme.upper()}_PROXY'] = proxy
            env[f'{scheme}_proxy'] = proxy
    cmd = agy_command() + ['-p', '/usage', '--output-format', 'json', '--print-timeout', '20s']
    proc = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding='utf-8', errors='replace', timeout=25, creationflags=NO_WINDOW)
    if proc.returncode != 0 and not proc.stdout.strip():
        detail = (proc.stderr or '').strip().splitlines()
        raise RuntimeError(detail[-1] if detail else f'agy 退出码 {proc.returncode}')
    return parse_usage_payload(proc.stdout)


def gemini_limits():
    last_error = None
    for token_dict in iter_agy_credentials():
        try:
            return fetch_quota_with_token(token_dict)
        except Exception as exc:
            last_error = exc
    try:
        return fetch_quota_via_cli()
    except Exception as exc:
        raise last_error or exc


def gemini_token_usage():
    gemini_dir = Path.home() / '.gemini'
    if not gemini_dir.is_dir():
        return {}
    today = dt.date.today()
    week_start = today - dt.timedelta(days=6)
    lifetime = 0
    recent = 0

    def add_record(tokens, timestamp):
        nonlocal lifetime, recent
        if not isinstance(tokens, (int, float)) or tokens <= 0:
            return
        count = int(tokens)
        lifetime += count
        parsed = parse_timestamp(timestamp)
        if parsed is not None and week_start <= parsed.date() <= today:
            recent += count

    for sub in ('antigravity', 'antigravity-cli'):
        for path in (gemini_dir / sub / 'brain').glob('*/.system_generated/logs/transcript.jsonl'):
            try:
                with path.open('r', encoding='utf-8', errors='replace') as f:
                    for line in f:
                        if 'tokens' not in line:
                            continue
                        try:
                            obj = json.loads(line)
                        except ValueError:
                            continue
                        model = str(obj.get('model') or '').lower()
                        if model and not model.startswith(('gemini', 'orchestrator')):
                            continue
                        total = obj.get('total_tokens')
                        if not isinstance(total, (int, float)):
                            total = sum(
                                obj.get(k, 0)
                                for k in ('input_tokens', 'cache_read_tokens', 'output_tokens', 'thinking_tokens')
                                if isinstance(obj.get(k), (int, float))
                            )
                        add_record(total, obj.get('created_at'))
            except OSError:
                continue

    for path in (gemini_dir / 'tmp').glob('*/chats/session-*'):
        try:
            if path.suffix == '.jsonl':
                with path.open('r', encoding='utf-8', errors='replace') as f:
                    for line in f:
                        if 'tokens' not in line:
                            continue
                        try:
                            obj = json.loads(line)
                        except ValueError:
                            continue
                        if obj.get('type') != 'gemini' or not isinstance(obj.get('tokens'), dict):
                            continue
                        tok = obj['tokens']
                        total = tok.get('total')
                        if not isinstance(total, (int, float)):
                            total = sum(
                                tok.get(k, 0)
                                for k in ('input', 'output', 'cached', 'thoughts', 'tool')
                                if isinstance(tok.get(k), (int, float))
                            )
                        add_record(total, obj.get('timestamp'))
            elif path.suffix == '.json':
                data = json.loads(path.read_text(encoding='utf-8', errors='replace'))
                for msg in (data.get('messages') if isinstance(data, dict) else None) or []:
                    if isinstance(msg, dict) and msg.get('type') == 'gemini' and isinstance(msg.get('tokens'), dict):
                        tok = msg['tokens']
                        add_record(tok.get('total'), msg.get('timestamp'))
        except (OSError, ValueError):
            continue

    return {'lifetime': lifetime, 'recent': recent}


def gemini_data():
    limits = gemini_limits()
    try:
        usage = gemini_token_usage()
    except Exception as e:
        if sys.stderr:
            print(f'Gemini Token 数据不可用：{e}', file=sys.stderr)
        usage = {}
    return {'limits': limits, 'usage': usage}


def compact(n):
    if n is None:
        return '--'
    if n >= 100_000_000:
        return f'{n / 100_000_000:.1f}亿'
    if n >= 10_000:
        return f'{n / 10_000:.1f}万'
    return str(n)


def draw_progress(im, bounds, remaining, fill):
    """Clip the fill to the same rounded outline so its left edge fits exactly."""
    x0, y0, x1, y1 = bounds
    if remaining is not None and remaining > 0:
        mask = Image.new('1', im.size, 0)
        shape = ImageDraw.Draw(mask)
        shape.rounded_rectangle(bounds, radius=7, fill=1)
        width = max(1, round((x1 - x0 + 1) * remaining / 100))
        cutoff = min(x1, x0 + width - 1)
        if cutoff < x1:
            shape.rectangle((cutoff + 1, y0, x1, y1), fill=0)
        im.paste(fill, (0, 0, im.width, im.height), mask)
    ImageDraw.Draw(im).rounded_rectangle(bounds, radius=7, outline=BLACK, width=1)


def draw_gemini(gemini, cfg):
    im, d, red, fonts = component_canvas(cfg, 'gemini', 'Gemini', 12, 42)
    f10, f11, f12, f13, f16, f19, f30 = fonts
    limits = gemini.get('limits', {}) if gemini else {}
    for key, y, fallback in [('primary', 41, '5小时剩余'), ('secondary', 135, '每周剩余')]:
        w = limits.get(key) or {}
        remaining = w.get('remaining')
        if not isinstance(remaining, (int, float)):
            used = w.get('usedPercent')
            remaining = max(0, min(100, 100 - used)) if isinstance(used, (int, float)) else None
        else:
            remaining = max(0, min(100, remaining))
        label = w.get('label') or fallback
        d.text((11, y), f'{remaining:g}%' if remaining is not None else '--%', font=f30, fill=red)
        reset = w.get('resetsAt')
        stamp = (dt.datetime.fromtimestamp(reset).strftime('%m-%d %H:%M')
                 if isinstance(reset, (int, float)) and reset > 0 else '--')
        detail = f'{label}  重置 {stamp}'
        detail_font = f13
        for size in (12, 11, 10):
            if d.textlength(detail, font=detail_font) <= 176:
                break
            detail_font = font(size, bold=True)
        d.text((12, y + 37), detail, font=detail_font, fill=BLACK)
        draw_progress(im, (12, y + 57, 181, y + 71), remaining, red)
    usage = gemini.get('usage', {}) if gemini else {}
    lifetime = usage.get('lifetime')
    recent = usage.get('recent')
    d.text((11, 229), '累计 Token', font=f13, fill=BLACK)
    d.text((105, 229), '近7日 Token', font=f13, fill=BLACK)
    left_edge = 11 + d.textlength('累计 Token', font=f13)
    for x, value, width in ((11, lifetime, 84), (105, recent, 84)):
        text = compact(value)
        value_font = font(22, bold=True)
        for size in range(21, 9, -1):
            if d.textlength(text, font=value_font) <= width:
                break
            value_font = font(size, bold=True)
        d.text((x, 251), text, font=value_font, fill=BLACK)
        if x == 11:
            left_edge = max(left_edge, x + d.textlength(text, font=value_font))
    divider_x = round((left_edge + 105) / 2)
    d.line((divider_x, 232, divider_x, 279), fill=BLACK)
    return im.crop((0, 0, 200, 282))


def fetch(cfg):
    return gemini_data()


def preview_data():
    return {'limits': {'primary': {'remaining': 85, 'label': '5小时剩余'},
                       'secondary': {'remaining': 92, 'label': '每周剩余'}},
            'usage': {'lifetime': 850000, 'recent': 210000}}


COMPONENT = {'preview_data': preview_data, 'id': 'gemini', 'label': 'Gemini', 'size': 'half', 'fetch': fetch,
             'draw': draw_gemini}
