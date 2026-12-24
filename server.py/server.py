import base64, json, os, time
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import requests
CARRIER = os.environ.get('CARRIER', 'local')
AI_PROVIDERS = [
    ('kilo', 'https://ai-gateway.kilo.ai/api/v1/chat/completions', 'kilo-auto/free'),
    ('ovh-qwen', 'https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions', 'Qwen3.8-27B'),
    ('ovh-gptoss', 'https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions', 'gpt-oss-120b'),
    ('pollinations', 'https://text.pollinations.ai/openai', 'openai-fast'),
]
LANG_NAMES = {'zh-CN': 'Simplified Chinese', 'zh': 'Simplified Chinese', 'en': 'English', 'ja': 'Japanese', 'ko': 'Korean', 'fr': 'French', 'de': 'German', 'es': 'Spanish', 'ru': 'Russian'}
def translate_google(text, source='auto', target='zh-CN'):
    r = requests.get('https://translate.googleapis.com/translate_a/single', params={'client': 'gtx', 'sl': source, 'tl': target, 'dt': 't', 'q': text}, timeout=30)
    r.raise_for_status(); data = r.json()
    return ''.join(seg[0] for seg in data[0] if seg and seg[0])
def translate_mymemory(text, source='ja', target='zh-CN'):
    src = 'ja' if source in ('auto', '') else source
    r = requests.get('https://api.mymemory.translated.net/get', params={'q': text, 'langpair': f'{src}|{target}'}, timeout=30)
    r.raise_for_status(); return r.json()['responseData']['translatedText']
def _ai_chat(url, model, messages, timeout=60):
    r = requests.post(url, json={'model': model, 'messages': messages, 'temperature': 0.2}, headers={'Content-Type': 'application/json', 'User-Agent': 'manga-translate/1.0'}, timeout=timeout)
    r.raise_for_status(); content = r.json()['choices'][0]['message']['content'].strip()
    if not content: raise ValueError('empty ai reply')
    return content
def translate_ai_batch(texts, source='auto', target='zh-CN', expert='通用'):
    tgt = LANG_NAMES.get(target, target)
    numbered = '\n'.join(f'{i + 1}. {t}' for i, t in enumerate(texts))
    messages = [{'role': 'system', 'content': f'You are a professional {expert} translator. Translate each numbered line into {tgt} naturally, preserving tone and names. Output ONLY the same numbered lines with translations, one per line, no explanation.'}, {'role': 'user', 'content': numbered}]
    errors = []
    for name, url, model in AI_PROVIDERS:
        try:
            out = _ai_chat(url, model, messages); lines = []
            for ln in out.splitlines():
                ln = ln.strip()
                if not ln: continue
                head, sep, rest = ln.partition('. ')
                lines.append(rest.strip() if sep and head.isdigit() else ln)
            if len(lines) >= len(texts) and all(lines[:len(texts)]): return lines[:len(texts)], f'ai-{name}:{model}'
            errors.append(f'{name}: incomplete {len(lines)}/{len(texts)}')
        except Exception as e: errors.append(f'{name}: {str(e)[:80]}')
    raise RuntimeError('; '.join(errors))
def translate_batch(texts, source='auto', target='zh-CN', engine='auto', expert='通用', fine=False):
    texts = [str(t) for t in texts]
    if engine == 'ai' or fine:
        t0 = time.time()
        try:
            res, method = translate_ai_batch(texts, source, target, expert)
            return {'translations': res, 'translated': res[0] if res else '', 'engine': 'ai', 'method': method, 'source': source, 'target': target, 'note': f'AI大模型翻译({method}),耗时{round(time.time() - t0, 1)}s'}
        except Exception as e:
            res = [translate_google(t, source, target) for t in texts]
            return {'translations': res, 'translated': res[0] if res else '', 'engine': 'google', 'method': 'fallback:google', 'source': source, 'target': target, 'note': f'AI免费接口限速/不可用({str(e)[:100]}),已自动切谷歌兜底'}
    if engine == 'mymemory':
        res = [translate_mymemory(t, source, target) for t in texts]
        return {'translations': res, 'translated': res[0] if res else '', 'engine': 'mymemory', 'method': 'mymemory', 'source': source, 'target': target}
    res, used = [], 'google'
    for t in texts:
        try: res.append(translate_google(t, source, target))
        except Exception: res.append(translate_mymemory(t, source, target)); used = 'mymemory'
    return {'translations': res, 'translated': res[0] if res else '', 'engine': used, 'method': used, 'source': source, 'target': target}
def translate(text, source='auto', target='zh-CN', engine='google', expert='通用', fine=False):
    return translate_batch([text], source, target, engine, expert, fine)
def ocr_image(raw):
    try:
        import numpy as np, cv2
        from rapidocr_onnxruntime import RapidOCR
    except Exception as e: raise RuntimeError(f'OCR dependencies unavailable on this carrier: {e}')
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if img is None: raise ValueError('invalid image')
    result, _ = RapidOCR()(img)
    lines = [{'box': [[float(x), float(y)] for x, y in box], 'text': text, 'score': float(score)} for box, text, score in (result or [])]
    return {'lines': lines, 'text': '\n'.join(x['text'] for x in lines)}
class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header('Content-Type', 'application/json; charset=utf-8'); self.send_header('Access-Control-Allow-Origin', '*'); self.send_header('Access-Control-Allow-Headers', 'Content-Type'); self.send_header('Access-Control-Allow-Methods', 'GET,POST,OPTIONS'); self.end_headers(); self.wfile.write(body)
    def do_OPTIONS(self): self._send(200, {'ok': True})
    def do_GET(self):
        u = urlparse(self.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path in ('/', '/health'): self._send(200, {'ok': True, 'service': 'manga-translate', 'carrier': CARRIER, 'endpoints': ['/health', '/translate', '/ocr'], 'ai': [p[0] for p in AI_PROVIDERS]})
        elif u.path == '/translate' and q.get('text'):
            try: self._send(200, translate(q['text'], q.get('source', 'auto'), q.get('target', 'zh-CN'), q.get('engine', 'google'), q.get('expert', '通用'), q.get('fine') in ('1', 'true')))
            except Exception as e: self._send(502, {'ok': False, 'error': str(e)})
        else: self._send(404, {'ok': False, 'error': 'not found'})
    def do_POST(self):
        u = urlparse(self.path); length = int(self.headers.get('Content-Length') or 0); raw = self.rfile.read(length) if length else b''
        try: data = json.loads(raw or b'{}')
        except Exception: data = {}
        try:
            if u.path == '/translate':
                texts = data.get('texts') or ([data['text']] if data.get('text') else None)
                if not texts: self._send(400, {'ok': False, 'error': 'text/texts required'}); return
                self._send(200, translate_batch(texts, data.get('source', 'auto'), data.get('target', 'zh-CN'), data.get('engine', 'auto'), data.get('expert', '通用'), bool(data.get('fine'))))
            elif u.path == '/ocr':
                img = base64.b64decode(data['image_base64']) if data.get('image_base64') else raw
                result = ocr_image(img)
                if data.get('translate') and result['text']: result['translation'] = translate(result['text'], data.get('source', 'auto'), data.get('target', 'zh-CN'), data.get('engine', 'google'))
                self._send(200, result)
            else: self._send(404, {'ok': False, 'error': 'not found'})
        except RuntimeError as e: self._send(503, {'ok': False, 'error': str(e)})
        except Exception as e: self._send(500, {'ok': False, 'error': str(e)})
    def log_message(self, *args): pass
if __name__ == '__main__':
    from http.server import HTTPServer
    HTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8000'))), Handler).serve_forever()
