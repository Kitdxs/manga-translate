import base64, hashlib, json, os, re, threading, time, ipaddress, socket
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, urlsplit
import requests

CARRIER = os.environ.get('CARRIER', 'local')
SESSION = requests.Session()  # 连接复用,省TLS握手
MAX_HTTP_BODY = int(os.environ.get('MAX_HTTP_BODY', str(14 * 1024 * 1024)))
MAX_IMAGE_BYTES = int(os.environ.get('MAX_IMAGE_BYTES', str(8 * 1024 * 1024)))

def _public_image_url(url):
    """仅允许公网 HTTP(S) 图片源；拒绝私网/环回/保留地址和非标准端口。"""
    u = urlsplit(str(url or ''))
    if u.scheme not in ('http', 'https') or not u.hostname or u.username or u.password:
        raise ValueError('image_url must be a public http(s) URL')
    if u.port not in (None, 80, 443):
        raise ValueError('image_url port is not allowed')
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == 'https' else 80), type=socket.SOCK_STREAM)
        ips = {ipaddress.ip_address(x[4][0].split('%')[0]) for x in infos}
    except Exception:
        raise ValueError('image_url host cannot be resolved')
    if not ips or any(not (ip.is_global and not ip.is_multicast and not ip.is_reserved) for ip in ips):
        raise ValueError('image_url must resolve only to public IP addresses')
    return url

def _download_image(url):
    # 不跟随重定向，避免跳转到内网地址；下载流式限长。
    _public_image_url(url)
    with SESSION.get(url, timeout=(5, 15), headers={'User-Agent':'Mozilla/5.0'},
                     allow_redirects=False, stream=True) as r:
        if 300 <= r.status_code < 400:
            raise ValueError('image_url redirects are not allowed')
        r.raise_for_status()
        cl = r.headers.get('Content-Length')
        if cl and int(cl) > MAX_IMAGE_BYTES:
            raise ValueError('image too large')
        chunks=[]; total=0
        for chunk in r.iter_content(65536):
            if not chunk: continue
            total += len(chunk)
            if total > MAX_IMAGE_BYTES: raise ValueError('image too large')
            chunks.append(chunk)
        return b''.join(chunks)
_CACHE = OrderedDict(); _CACHE_LOCK = threading.Lock(); CACHE_MAX = 3000
def _ck(text, source, target, engine):
    return hashlib.sha1(f'{source}>{target}:{engine}:{text}'.encode()).hexdigest()
def cache_get(k):
    with _CACHE_LOCK:
        v = _CACHE.get(k)
        if v is not None: _CACHE.move_to_end(k)
        return v
def cache_put(k, v):
    with _CACHE_LOCK:
        _CACHE[k] = v; _CACHE.move_to_end(k)
        while len(_CACHE) > CACHE_MAX: _CACHE.popitem(last=False)


# 整章上下文记忆(2026-12-24合并,源自xiaoman-translate-project/server/api/context_memory.py,自研):
# 三层=作品术语表/章节关系风格摘要/相邻页对话。载体无状态:存/tmp临时文件,重启丢失,
# 以PWA每次请求带glossary/context字段为主;无上下文时行为与旧版一致。旧代码零删除,只加。
_CTX_MAX_PROMPT=3200
def _ctx_clip(v,n):
    v=str(v or '').strip(); return v[:n]
class _ContextStore:
    def __init__(self):
        self.path=os.environ.get('XIAOMAN_CONTEXT_PATH','/tmp/xiaoman-context-memory.json')
        self.lock=threading.RLock(); self.data={'series':{}}
        try:
            with open(self.path,encoding='utf-8') as f: d=json.load(f)
            if isinstance(d,dict) and isinstance(d.get('series'),dict): self.data=d
        except Exception: pass
    def _save(self):
        try:
            tmp=self.path+'.tmp'
            with open(tmp,'w',encoding='utf-8') as f: json.dump(self.data,f,ensure_ascii=False)
            os.replace(tmp,self.path)
        except Exception: pass  # /tmp不可写不阻塞翻译
    def _series(self,sid,create=False):
        sid=_ctx_clip(sid,80)
        if not sid: return None
        v=self.data['series'].get(sid)
        if v is None and create:
            v={'glossary':{},'chapters':{}}; self.data['series'][sid]=v
        return v
    def get_glossary(self,sid):
        with self.lock:
            v=self._series(sid); return dict(v['glossary']) if v else {}
    def put_glossary(self,sid,glossary):
        if not isinstance(glossary,dict): return {}
        with self.lock:
            v=self._series(sid,create=True)
            if v is None: return {}
            for src,val in list(glossary.items())[:500]:
                src=_ctx_clip(src,80)
                if not src: continue
                if isinstance(val,dict):
                    target=_ctx_clip(val.get('target') or val.get('translated'),80)
                    cat=_ctx_clip(val.get('category') or '专有名词',20)
                    aliases=[_ctx_clip(a,80) for a in (val.get('aliases') or []) if _ctx_clip(a,80)][:8]
                else: target,cat,aliases=_ctx_clip(val,80),'专有名词',[]
                if target: v['glossary'][src]={'target':target,'category':cat,'aliases':aliases}
            while len(v['glossary'])>500: v['glossary'].pop(next(iter(v['glossary'])))
            self._save(); return dict(v['glossary'])
    def get_chapter(self,sid,cid):
        with self.lock:
            v=self._series(sid); ch=(v or {}).get('chapters',{}).get(_ctx_clip(cid,80)) if v else None
            if not ch: return {'relations':'','style':'','summary':'','pages':{}}
            return {'relations':ch.get('relations',''),'style':ch.get('style',''),'summary':ch.get('summary',''),'pages':dict(ch.get('pages') or {})}
    def put_chapter(self,sid,cid,relations=None,style=None,summary=None):
        with self.lock:
            v=self._series(sid,create=True); cid=_ctx_clip(cid,80)
            if v is None or not cid: return self.get_chapter(sid,cid)
            ch=v['chapters'].setdefault(cid,{'relations':'','style':'','summary':'','pages':{}})
            if relations is not None: ch['relations']=_ctx_clip(relations,1200)
            if style is not None: ch['style']=_ctx_clip(style,1200)
            if summary is not None: ch['summary']=_ctx_clip(summary,1200)
            self._save(); return self.get_chapter(sid,cid)
    def append_page(self,sid,cid,pid,seq,items):
        sid,cid,pid=_ctx_clip(sid,80),_ctx_clip(cid,80),_ctx_clip(pid,80)
        if not (sid and cid and pid) or not items: return False
        dlg=[{'original':_ctx_clip(i.get('text'),160),'translated':_ctx_clip(i.get('translation'),160)} for i in items[:12] if i.get('text')]
        if not dlg: return False
        with self.lock:
            v=self._series(sid,create=True)
            ch=v['chapters'].setdefault(cid,{'relations':'','style':'','summary':'','pages':{}})
            ch['pages'][pid]={'seq':seq,'dialogue':dlg,'updated_at':int(time.time())}
            if len(ch['pages'])>80:
                its=sorted(ch['pages'].items(),key=lambda kv:(kv[1].get('seq') is None,kv[1].get('seq') or 0,kv[1].get('updated_at') or 0))
                ch['pages']=dict(its[-80:])
            # 摘要由当前保留页面重建；同一 page_id 重译只覆盖，不重复追加。
            ordered=sorted(ch['pages'].items(), key=lambda kv:(kv[1].get('seq') is None, kv[1].get('seq') or 0, kv[1].get('updated_at') or 0))
            lines=[]
            for page_key, page in ordered:
                translated=' / '.join(d.get('translated','') for d in page.get('dialogue') or [] if d.get('translated'))
                if translated: lines.append('[%s] %s' % (page_key, _ctx_clip(translated,200)))
            ch['summary']='\n'.join(lines)[-1200:]
            self._save()
        return True
    def build_prompt(self,sid,cid=None,pid=None,seq=None,extra=''):
        glossary=self.get_glossary(sid) if sid else {}
        ch=self.get_chapter(sid,cid) if (sid and cid) else {'relations':'','style':'','summary':'','pages':{}}
        adj=[]
        pages=ch.get('pages') or {}
        if cid and seq is not None:
            for want,label in ((seq-1,'前一页'),(seq+1,'后一页')):
                for k,pg in pages.items():
                    if pg.get('seq')==want and k!=pid: adj.append((label,k,pg))
        if cid and not adj and pid:
            m=re.search(r'(\d+)\D*$',str(pid))
            if m:
                n=int(m.group(1))
                for k,pg in pages.items():
                    m2=re.search(r'(\d+)\D*$',k)
                    if m2 and k!=pid and abs(int(m2.group(1))-n)==1:
                        adj.append(('前一页' if int(m2.group(1))<n else '后一页',k,pg))
        extra=_ctx_clip(extra,_CTX_MAX_PROMPT)
        if not glossary and not ch['relations'] and not ch['style'] and not ch['summary'] and not adj and not extra:
            return '',{'glossary_terms':0,'adjacent_pages':[]}
        parts=['【整章上下文记忆:人物称呼/语气/专有名词必须前后一致,冲突时术语表优先】']
        if glossary: parts.append('作品术语表:'+'; '.join('%s(%s)=%s'%(k,e.get('category','专有名词'),e['target']) for k,e in list(glossary.items())[:120]))
        if ch['relations']: parts.append('人物关系:'+ch['relations'])
        if ch['style']: parts.append('说话风格:'+ch['style'])
        if ch['summary']: parts.append('本章剧情摘要:'+ch['summary'][-800:])
        for label,k,pg in adj:
            dlg='; '.join('%s→%s'%(d['original'],d['translated']) for d in pg.get('dialogue') or [])
            if dlg: parts.append('%s(%s)已译对话,注意指代:%s'%(label,k,dlg))
        if extra: parts.append(extra)
        return '\n'.join(parts)[:_CTX_MAX_PROMPT],{'glossary_terms':len(glossary),'adjacent_pages':[k for _,k,_ in adj]}
    def fingerprint(self,sid,cid=None,extra=''):
        glossary=self.get_glossary(sid) if sid else {}
        ch=self.get_chapter(sid,cid) if (sid and cid) else {}
        pages=ch.get('pages') or {}
        adjacent=[]
        for key, page in sorted(pages.items()):
            adjacent.append((key, page.get('seq'), page.get('dialogue') or []))
        stable={'glossary':glossary,'relations':ch.get('relations',''),'style':ch.get('style',''),
                'adjacent_pages':adjacent,'extra':_ctx_clip(extra,_CTX_MAX_PROMPT)}
        if not glossary and not stable['relations'] and not stable['style'] and not adjacent and not stable['extra']: return ''
        return hashlib.sha256(json.dumps(stable,ensure_ascii=False,sort_keys=True).encode()).hexdigest()[:16]
    def enforce(self,sid,items):
        glossary=self.get_glossary(sid) if sid else {}
        if not glossary: return 0,[]
        fixed,violations=0,[]
        for it in items:
            orig,tr=it.get('text') or '',it.get('translation') or ''
            for src,e in glossary.items():
                if src not in orig: continue
                target=e['target']
                if target in tr: continue
                hit=next((a for a in e.get('aliases') or [] if a and a in tr),None)
                if hit: tr=tr.replace(hit,target); fixed+=1
                elif orig.strip()==src: tr=target; fixed+=1
                else: violations.append({'term':src,'expected':target,'original':orig,'translated':tr})
            it['translation']=tr
        return fixed,violations
try:
    # 正式共享实现：与独立上下文模块统一；模块缺失时回退内嵌版本，保持单文件可运行。
    from 上下文记忆模块 import ContextStore as _UnifiedContextStore
    _CONTEXT = _UnifiedContextStore(path=os.environ.get('XIAOMAN_CONTEXT_PATH') or None)
except Exception:
    _CONTEXT = _ContextStore()
def _ctx_prepare(series_id=None,chapter_id=None,page_id=None,page_index=None,glossary=None,context=None):
    """请求带字段优先写入/tmp存储,再拼三层提示。context可为字符串(PWA)或对象。"""
    extra=''
    if isinstance(context,str): extra=context
    elif isinstance(context,dict):
        extra=str(context.get('prompt') or context.get('extra') or '')
        if isinstance(context.get('glossary'),dict) and not glossary: glossary=context['glossary']
        if series_id and chapter_id and any(context.get(k) is not None for k in ('relations','style','summary')):
            _CONTEXT.put_chapter(series_id,chapter_id,context.get('relations'),context.get('style'),context.get('summary'))
        adj=context.get('adjacent') or context.get('adjacent_dialogue')
        if adj and series_id and chapter_id:
            # 相邻页对话以文本进extra,指代不断(不冒充本页)
            extra=(extra+'\n相邻页已译对话:'+_ctx_clip(json.dumps(adj,ensure_ascii=False),1200)).strip()
    if series_id and isinstance(glossary,dict) and glossary: _CONTEXT.put_glossary(series_id,glossary)
    seq=page_index if isinstance(page_index,int) else None
    prompt,meta=_CONTEXT.build_prompt(series_id,chapter_id,page_id,seq,extra)
    meta['fingerprint']=_CONTEXT.fingerprint(series_id,chapter_id,extra)
    meta['storage']=getattr(_CONTEXT,'path','/tmp/xiaoman-context-memory.json')+' (建议挂载持久卷；多载体间仍需请求携带上下文)'
    return prompt,meta

# AI翻译:免费免密钥大模型轮换(2026-12-24实测),无硬编码密钥。
# Kilo匿名约100次/小时/IP(提示词可能被上游记录,勿传隐私);OVH匿名2次/分/IP/模型;
# Pollinations匿名约1次/45秒/网络。全挂自动切谷歌,不中断。
AI_PROVIDERS = [
    # 2026-12-24模型升级实测(8句日英漫画句):Solar Mini 4.5免费版1.6-2.0s全对,
    # 现网kilo-auto载体4.3s;Nemotron Lightning/Flint/openrouter-free 20-40s超时不接;
    # OVH新模型VM出口429限速未验质量,载体不同IP作轮换后备;Olala专用翻译
    # 金融向+中位16s不接批量。免费模型提示词可能被上游记录,勿传隐私。
    ('kilo-solar', 'https://ai-gateway.kilo.ai/api/v1/chat/completions', 'upstage/solar-mini-4-5-free'),
    ('kilo', 'https://ai-gateway.kilo.ai/api/v1/chat/completions', 'kilo-auto/free'),
    ('ovh-qwen36', 'https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions', 'qwen3.6-35b-a3b'),
    ('ovh-deepseek', 'https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions', 'DeepSeek-V4.1-Flash-1017'),
    ('ovh-qwen35-397b', 'https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions', 'Qwen3.5-397B-A17B'),
    ('ovh-qwen', 'https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions', 'Qwen3.8-27B'),
    ('ovh-gptoss', 'https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions', 'gpt-oss-120b'),
    ('kilo-glyph', 'https://ai-gateway.kilo.ai/api/v1/chat/completions', 'stealth/glyph-cluster'),
    ('pollinations', 'https://text.pollinations.ai/openai', 'openai-fast'),
]
LANG_NAMES = {'zh-CN': 'Simplified Chinese', 'zh': 'Simplified Chinese', 'en': 'English',
              'ja': 'Japanese', 'ko': 'Korean', 'fr': 'French', 'de': 'German',
              'es': 'Spanish', 'ru': 'Russian'}

# Argos离线引擎(MIT/CC0,模型en_zh+ja_en)+LibreTranslate兼容API层(自研实现,未抄AGPL代码)
# 融合方式:LibreTranslate式接口(/libretranslate/translate|/languages|/detect及/translate的q格式)
# 底层优先Argos离线(ctranslate2直跑,免stanza/torch),无模型载体自动切谷歌并在method如实标注。
_ARGOS_CACHE = {}; _ARGOS_OK = None
def _argos_root():
    here = os.path.dirname(os.path.abspath(__file__))
    for c in [os.environ.get('ARGOS_MODEL_DIR'), os.path.join(here, 'argos-models'),
              os.path.join(here, '..', 'argos-models'), '/app/argos-models',
              os.path.join(os.getcwd(), 'argos-models')]:
        if c and os.path.isdir(c): return c
    return None
def _argos_pair_dir(root, pair):
    base = os.path.join(root, pair)
    if not os.path.isdir(base): return None
    if os.path.isfile(os.path.join(base, 'sentencepiece.model')): return base
    for sub in sorted(os.listdir(base)):
        d = os.path.join(base, sub)
        if os.path.isfile(os.path.join(d, 'sentencepiece.model')) and os.path.isdir(os.path.join(d, 'model')): return d
    return None
def argos_available():
    global _ARGOS_OK
    if _ARGOS_OK is None:
        root = _argos_root()
        try:
            import ctranslate2, sentencepiece  # noqa
            _ARGOS_OK = bool(root and _argos_pair_dir(root, 'en_zh'))
        except Exception:
            _ARGOS_OK = False
    return _ARGOS_OK
def _argos_load(pair):
    if pair not in _ARGOS_CACHE:
        import ctranslate2, sentencepiece as spm
        d = _argos_pair_dir(_argos_root(), pair)
        if not d: raise RuntimeError(f'argos model {pair} missing')
        sp = spm.SentencePieceProcessor(); sp.load(os.path.join(d, 'sentencepiece.model'))
        tr = ctranslate2.Translator(os.path.join(d, 'model'), device='cpu', inter_threads=1, intra_threads=2)
        _ARGOS_CACHE[pair] = (sp, tr)
    return _ARGOS_CACHE[pair]
def _split_chunks(text, limit=420):
    # Argos官方:seq2seq单次约150 token,长段先按句切分再批量(2026-12-24长段实测漏译/截断)
    parts=re.split(r'(?<=[.!?。！？;；])\s+', text.strip())
    chunks=[]; cur=''
    for part in parts:
        if len(cur)+len(part)+1<=limit: cur=(cur+' '+part).strip()
        else:
            if cur: chunks.append(cur)
            while len(part)>limit: chunks.append(part[:limit]); part=part[limit:]
            cur=part
    if cur: chunks.append(cur)
    return chunks or [text]
def _argos_pair_batch(pair, texts, num_hypotheses=1):
    sp, tr = _argos_load(pair)
    # 长文切块后一次批量,按原序拼回;alternatives走beam多假设(LibreTranslate官方参数)
    flat=[]; owner=[]
    for i,t in enumerate(texts):
        for c in _split_chunks(t): flat.append(c); owner.append(i)
    toks=[sp.encode(t, out_type=str) for t in flat]
    outs=tr.translate_batch(toks, beam_size=max(4,num_hypotheses), num_hypotheses=num_hypotheses)
    if num_hypotheses>1:
        per=[[] for _ in texts]
        for idx,o in zip(owner,outs):
            hyps=[sp.decode(h).replace('▁','').strip() for h in o.hypotheses]
            if not per[idx]: per[idx]=hyps
            else: per[idx]=[(a+' '+b).strip() for a,b in zip(per[idx],hyps)]
        return per
    out=['']*len(texts)
    for idx,o in zip(owner,outs):
        out[idx]=(out[idx]+' '+sp.decode(o.hypotheses[0]).replace('▁','').strip()).strip()
    return out
def detect_lang(text):
    if re.search(r'[\u3040-\u30ff]', text): return 'ja'
    if re.search(r'[\uac00-\ud7a3]', text): return 'ko'
    if re.search(r'[\u4e00-\u9fff]', text): return 'zh'
    if re.search(r'[\u0400-\u04ff]', text): return 'ru'
    return 'en'
def argos_translate_batch(texts, source='auto', target='zh-CN'):
    """离线:en->zh直译,ja->en->zh中转,ja->en;其余抛错由调用方兜底。"""
    tgt = 'zh' if target.startswith('zh') else target
    srcs = [detect_lang(t) if source in ('auto', '') else source for t in texts]
    out = [None] * len(texts)
    for src in set(srcs):
        idx = [i for i, s in enumerate(srcs) if s == src]
        batch = [texts[i] for i in idx]
        if src == tgt: res = batch
        elif (src, tgt) == ('en', 'zh'): res = _argos_pair_batch('en_zh', batch)
        elif (src, tgt) == ('ja', 'en'): res = _argos_pair_batch('ja_en', batch)
        elif (src, tgt) == ('ja', 'zh'): res = _argos_pair_batch('en_zh', _argos_pair_batch('ja_en', batch))
        else: raise RuntimeError(f'argos offline pair {src}->{tgt} not installed')
        for i, r in zip(idx, res): out[i] = r
    return out
def libre_languages():
    return [{'code': 'en', 'name': 'English', 'targets': ['zh', 'ja']},
            {'code': 'ja', 'name': 'Japanese', 'targets': ['en', 'zh']},
            {'code': 'zh', 'name': 'Chinese', 'targets': ['en']}]
def libre_detect(q):
    texts = q if isinstance(q, list) else [q]
    return [{'language': detect_lang(str(t)), 'confidence': 90.0} for t in texts]
def libre_translate(q, source='auto', target='zh', alternatives=0, glossary=None, fmt='text'):
    """LibreTranslate兼容(官方docs.libretranslate.com):q/alternatives/glossary/format=html。
    Argos优先,无模型切谷歌;术语表占位保护,html只译文本节点保标签。"""
    texts=[str(t) for t in q] if isinstance(q,list) else [str(q)]
    tgt='zh-CN' if target in ('zh','zh-CN') else target
    gloss={str(k):str(v) for k,v in (glossary or {}).items() if k and v} if isinstance(glossary,dict) else {}
    def protect(t):
        holders=[]
        for k,v in sorted(gloss.items(),key=lambda kv:-len(kv[0])):
            if k.lower() in t.lower():
                t=re.sub(re.escape(k),f' [[G{len(holders)}]] ',t,flags=re.I); holders.append(v)
        return t,holders
    def restore(t,holders):
        for i,v in enumerate(holders): t=re.sub(rf'\[\[G{i}\]\]',v,t,flags=re.I)
        return t
    def run(ts):
        if fmt=='html':
            out=[]
            for t in ts:
                segs=re.split(r'(<[^>]+>)',t); plain=[x for x in segs if x and not x.startswith('<') and x.strip()]
                tr=run_plain(plain)[0] if plain else []; it=iter(tr)
                out.append(''.join(next(it) if (x and not x.startswith('<') and x.strip()) else x for x in segs))
            return out,'argos-offline' if argos_available() else 'fallback:google(no argos)'
        return run_plain(ts)
    def run_plain(ts):
        if not ts: return [],'argos-offline'
        prot=[protect(t) for t in ts]; clean=[x[0] for x in prot]
        try:
            if not argos_available(): raise RuntimeError('argos model not on this carrier')
            res,method=argos_translate_batch(clean,source,tgt),'argos-offline'
        except Exception as e:
            res,method=_google_many(clean,source,tgt),f'fallback:google({str(e)[:50]})'
        return [restore(r,h) for r,(_,h) in zip(res,prot)],method
    res,method=run(texts)
    det=detect_lang(re.sub(r'<[^>]+>','',texts[0])) if texts else 'en'
    out={'translatedText':res if isinstance(q,list) else (res[0] if res else ''),
         'detectedLanguage':{'confidence':90.0,'language':det},'method':method}
    n=int(alternatives or 0)
    if n>0 and argos_available() and fmt!='html':
        try:
            src=det if source in ('auto','') else source; tg='zh' if tgt.startswith('zh') else tgt
            pair={( 'en','zh'):'en_zh',('ja','en'):'ja_en'}.get((src,tg))
            if pair:
                hyps=_argos_pair_batch(pair,texts,num_hypotheses=min(n+1,5))
                alts=[[h for h in hs[1:] if h and h!=res[i]][:n] for i,hs in enumerate(hyps)]
                out['alternatives']=alts if isinstance(q,list) else (alts[0] if alts else [])
        except Exception: out['alternatives']=[] if not isinstance(q,list) else [[] for _ in texts]
    return out

# 漫画视觉OCR:免费AI视觉模型轮换(2026-12-24实测Qwen3.5-9B识别英文漫画气泡+坐标+译文)
VISION_PROVIDERS=[
 ('ovh-qwen36-35b','https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions','qwen3.6-35b-a3b'),
 ('ovh-qwen3vl','https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions','qwen3-vl-30b-a3b'),
 ('ovh-qwen35','https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions','Qwen3.5-9B'),
 ('ovh-gemma','https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions','gemma-4-26b-a4b'),
 ('ovh-nemotron','https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions','nemotron3-omni-30b'),
 ('kilo-vl','https://ai-gateway.kilo.ai/api/v1/chat/completions','nvidia/nemotron-3.5-super-vl:free'),
 ('ovh-qwen38','https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions','Qwen3.8-27B'),
 ('ovh-qwen25vl','https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions','Qwen2.5-VL-72B-Instruct'),
 ('ovh-mistral','https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions','mistral-small-3.2-24b-instruct-2506'),
]

# --- V5.3 视觉健康管理:429按Retry-After冷却+指数退避,503熔断,连续失败计数,
# 成功渐进恢复权重;全不可用时不盲轮换,直接报等待秒数。全局视觉并发信号量(非图片并发):
# 同一载体同时只放行有限视觉请求,防多图并发把免费额度瞬间打爆。Solar是文本模型,不在此池,不误判。
import random as _random
from email.utils import parsedate_to_datetime as _pdt
_VISION_HEALTH={name:{'fail':0,'cool_until':0.0,'weight':1.0,'last_status':None,'last_error':''} for name,_,_ in VISION_PROVIDERS}
for _extra in ('zhipu','gemini','local-ocr'): _VISION_HEALTH.setdefault(_extra,{'fail':0,'cool_until':0.0,'weight':1.0,'last_status':None,'last_error':''})
_VISION_LOCK=threading.Lock()
_VISION_SEM=threading.BoundedSemaphore(int(os.environ.get('VISION_CONCURRENCY','2')))
_DOTS_HEALTH={'fail':0,'cool_until':0.0,'weight':1.0,'last_status':None,'last_error':''}
class VisionUnavailable(RuntimeError):
    """视觉全不可用:携带 retry_after 秒与结构化详情,客户端据此等待,不切载体重耗额度。"""
    def __init__(self,msg,retry_after=60,detail=None):
        super().__init__(msg); self.retry_after=int(max(1,retry_after)); self.detail=detail or {}
def _retry_after_secs(headers,default=60):
    try:
        v=(headers or {}).get('Retry-After') or (headers or {}).get('retry-after')
        if v is None: return default
        v=str(v).strip()
        if v.isdigit(): return max(1,min(3600,int(v)))
        dt=_pdt(v)
        if dt is not None:
            import datetime as _dt
            return max(1,min(3600,int(dt.timestamp()-time.time())))
    except Exception: pass
    return default
def _vh_mark(name,status,headers=None,error=''):
    """记录一次视觉结果。429:Retry-After或指数退避(30*2^fail,上限600)+抖动;503:熔断120s起指数;
    其他失败:连续计数,3次起短冷却;成功:清零并渐进恢复权重。返回冷却秒数。"""
    now=time.time()
    with _VISION_LOCK:
        h=_DOTS_HEALTH if name=='dots.mocr' else _VISION_HEALTH.setdefault(name,{'fail':0,'cool_until':0.0,'weight':1.0,'last_status':None,'last_error':''})
        h['last_status']=status; h['last_error']=str(error or '')[:160]
        if status==200:
            h['fail']=0; h['cool_until']=0.0; h['weight']=min(1.0,h.get('weight',1.0)+0.25); return 0
        h['fail']=h.get('fail',0)+1; h['weight']=max(0.05,h.get('weight',1.0)*0.5)
        if status==429:
            base=_retry_after_secs(headers,default=min(600,30*(2**min(h['fail']-1,4))))
            cool=base+_random.uniform(0,min(10,base*0.1))
        elif status==503:
            cool=min(900,120*(2**min(h['fail']-1,3)))+_random.uniform(0,10)
        elif status in (500,502,504) or status is None:
            cool=min(300,20*(2**min(h['fail']-1,4))) if h['fail']>=2 else 0
        else:
            cool=30 if h['fail']>=3 else 0
        if cool: h['cool_until']=max(h.get('cool_until',0),now+cool)
        return int(cool)
def _vh_available():
    now=time.time()
    with _VISION_LOCK:
        return [pr for pr in VISION_PROVIDERS if _VISION_HEALTH[pr[0]]['cool_until']<=now]
def _vh_snapshot():
    now=time.time()
    with _VISION_LOCK:
        out={k:{'fail':v['fail'],'cooling':max(0,int(v['cool_until']-now)),'weight':round(v['weight'],2),'last_status':v['last_status']} for k,v in _VISION_HEALTH.items()}
        out['dots.mocr']={'fail':_DOTS_HEALTH['fail'],'cooling':max(0,int(_DOTS_HEALTH['cool_until']-now)),'weight':round(_DOTS_HEALTH['weight'],2),'last_status':_DOTS_HEALTH['last_status']}
        out['channels']=_channel_snapshot()
        return out
def _vh_wait_secs():
    now=time.time(); waits=[]
    with _VISION_LOCK:
        for v in list(_VISION_HEALTH.values())+[_DOTS_HEALTH]:
            if v['cool_until']>now: waits.append(v['cool_until']-now)
    return int(min(waits)) if waits else 60
# 同图任务锁:同图片指纹+语言+上下文指纹并发只跑一份,其余等待复用结果(全局URL/内容锁)
_MANGA_LOCKS={}; _MANGA_LOCKS_GUARD=threading.Lock(); _MANGA_RESULT_CACHE=OrderedDict()
def _manga_fingerprint(raw,source,target,ctx_fp):
    return hashlib.sha256(raw).hexdigest()[:32]+'|'+str(source)+'>'+str(target)+'|'+str(ctx_fp or '')
def _parse_items(content):
    if not content: return None
    m=re.search(r'\[.*\]',content,re.S)
    arr=None
    if m:
        try: arr=json.loads(m.group(0))
        except Exception: arr=None
    if arr is None:
        # 模型思考占token导致JSON截断时,抢救已完整的对象
        arr=[]
        for om in re.finditer(r'\{[^{}]*"box"\s*:\s*\[[^\]]*\][^{}]*\}',content,re.S):
            try: arr.append(json.loads(om.group(0)))
            except Exception: pass
        if not arr: return None
    items=[]
    for it in arr if isinstance(arr,list) else []:
        if not isinstance(it,dict): continue
        text=str(it.get('text') or '').strip(); tr=str(it.get('translation') or '').strip(); box=it.get('box')
        if not text or not tr or not (isinstance(box,list) and len(box)==4): continue
        try: box=[max(0,min(1000,float(x))) for x in box]
        except Exception: continue
        if box[2]<=box[0] or box[3]<=box[1]: continue
        w,h=box[2]-box[0],box[3]-box[1]
        if w<25 or h<12: continue
        if w>880 and h>520: continue  # 整图大框=幻觉
        if len(tr)>max(90,w*h/900): continue  # 框小字多=乱码堆叠
        if '\ufffd' in text+tr: continue
        items.append({'text':text,'translation':tr,'box':box})
    # 去重叠框(保留面积小更贴合的)+阅读顺序排序
    items.sort(key=lambda it:(it['box'][2]-it['box'][0])*(it['box'][3]-it['box'][1]))
    kept=[]
    for it in items:
        dup=False
        for k in kept:
            ix=max(0,min(it['box'][2],k['box'][2])-max(it['box'][0],k['box'][0]))
            iy=max(0,min(it['box'][3],k['box'][3])-max(it['box'][1],k['box'][1]))
            if ix*iy>0.55*min((it['box'][2]-it['box'][0])*(it['box'][3]-it['box'][1]),(k['box'][2]-k['box'][0])*(k['box'][3]-k['box'][1])): dup=True;break
        if not dup: kept.append(it)
    kept.sort(key=lambda it:(it['box'][1]//60,it['box'][0]))
    return kept or None
# 2026-12-24新快链路:VLM Run匿名OCR dots.mocr(10/min,30/hr,100/day/IP,免密钥免绑卡)
# 实测日英样本1.25s、韩/竖排日样本1.14s均5/5气泡全对带像素坐标;接Solar批量翻译全程约2.8s。
# 失败/无字自动落回下方AI视觉轮换,旧通道不删。图片会发往VLM Run,勿传隐私图。
def _img_dims(raw):
    try:
        if raw[:8]==b'\x89PNG\r\n\x1a\n': return int.from_bytes(raw[16:20],'big'),int.from_bytes(raw[20:24],'big')
        if raw[:6] in (b'GIF87a',b'GIF89a'): return int.from_bytes(raw[6:8],'little'),int.from_bytes(raw[8:10],'little')
        if raw[:2]==b'\xff\xd8':
            i=2
            while i+9<len(raw):
                if raw[i]!=0xff: i+=1; continue
                m=raw[i+1]
                if m in (0xc0,0xc1,0xc2): return int.from_bytes(raw[i+7:i+9],'big'),int.from_bytes(raw[i+5:i+7],'big')
                i+=2+int.from_bytes(raw[i+2:i+4],'big')
        if raw[:4]==b'RIFF' and raw[8:12]==b'WEBP':
            if raw[12:16]==b'VP8X': return int.from_bytes(raw[24:27],'little')+1,int.from_bytes(raw[27:30],'little')+1
            if raw[12:16]==b'VP8 ': return int.from_bytes(raw[26:28],'little')&0x3fff,int.from_bytes(raw[28:30],'little')&0x3fff
            if raw[12:16]==b'VP8L':
                v=int.from_bytes(raw[21:25],'little'); return (v&0x3fff)+1,((v>>14)&0x3fff)+1
    except Exception: pass
    return None
_DOTS_DOWN_UNTIL=[0]  # 兼容旧引用;V5.3以_DOTS_HEALTH冷却为准
def _dots_ocr_items(image_b64,mime):
    _cool=max(0,int(_DOTS_HEALTH['cool_until']-time.time()))
    if _cool>0: raise VisionUnavailable(f'dots.mocr 冷却中，约{_cool}秒后恢复',retry_after=_cool,detail={'provider':'dots.mocr','status':429})
    raw=base64.b64decode(image_b64, validate=True);
    if len(raw)>MAX_IMAGE_BYTES: raise ValueError('image too large')
    dims=_img_dims(raw)
    r=SESSION.post('https://gateway.vlm.run/openai/chat/completions',json={
        'model':'rednote-hilab/dots.mocr','messages':[{'role':'user','content':[
        {'type':'text','text':'Read every speech bubble in this comic image. Return a JSON list of {"bbox":[x1,y1,x2,y2],"text":"..."} entries.'},
        {'type':'image_url','image_url':{'url':'data:'+mime+';base64,'+image_b64}}]}],
        'temperature':0.1,'max_tokens':3000},
        headers={'Content-Type':'application/json','User-Agent':'manga-translate/1.0'},timeout=20)
    if r.status_code in (429,503):
        _c=_vh_mark('dots.mocr',r.status_code,r.headers)
        _DOTS_DOWN_UNTIL[0]=_DOTS_HEALTH['cool_until']
        raise VisionUnavailable(f'dots.mocr {r.status_code}，冷却约{_c}秒',retry_after=_c,detail={'provider':'dots.mocr','status':r.status_code})
    if r.status_code>=400: _vh_mark('dots.mocr',r.status_code,r.headers)
    r.raise_for_status(); _vh_mark('dots.mocr',200)
    content=r.json()['choices'][0]['message'].get('content') or ''
    m=re.search(r'\[.*\]',content,re.S)
    if not m: return None
    arr=json.loads(m.group(0)); items=[]
    for it in arr if isinstance(arr,list) else []:
        if not isinstance(it,dict): continue
        text=str(it.get('text') or it.get('label') or '').strip(); box=it.get('bbox') or it.get('box')
        if not text or not (isinstance(box,list) and len(box)==4): continue
        if not re.search(r'[A-Za-z0-9\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7a3]',text): continue  # ○等图形伪字过滤
        if text.lower() in ('original text','blue circle','pink circle','green circle'): continue
        try: box=[float(x) for x in box]
        except Exception: continue
        mode=os.environ.get('DOTS_COORD_MODE','auto').lower()  # auto|normalized_1|normalized_1000|pixels
        if mode=='normalized_1' or (mode=='auto' and max(box)<=1.5):
            box=[box[0]*1000,box[1]*1000,box[2]*1000,box[3]*1000]
        elif mode=='normalized_1000' or (mode=='auto' and dims and max(dims)>1000 and max(box)<=1000):
            pass  # 已是0..1000
        elif dims:
            box=[box[0]/dims[0]*1000,box[1]/dims[1]*1000,box[2]/dims[0]*1000,box[3]/dims[1]*1000]
        box=[max(0,min(1000,x)) for x in box]
        if box[2]-box[0]<20 or box[3]-box[1]<10: continue
        items.append({'text':' '.join(text.split()),'box':box})
    return items or None

def _parse_vision_ocr(content):
    """视觉模型只提取原文与坐标，翻译统一交给文本模型。"""
    if not content: return None
    m=re.search(r'\[.*\]', content, re.S)
    if not m: return None
    try: arr=json.loads(m.group(0))
    except Exception: return None
    out=[]
    for it in arr if isinstance(arr,list) else []:
        if not isinstance(it,dict): continue
        text=str(it.get('text') or '').strip(); box=it.get('box') or it.get('bbox')
        if not text or not isinstance(box,list) or len(box)!=4: continue
        try: box=[float(x) for x in box]
        except Exception: continue
        if max(box)<=1.5: box=[x*1000 for x in box]
        box=[max(0,min(1000,x)) for x in box]
        if box[2]<=box[0] or box[3]<=box[1] or box[2]-box[0]<20 or box[3]-box[1]<10: continue
        if not re.search(r'[A-Za-z0-9\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7a3]',text): continue
        out.append({'text':' '.join(text.split()),'box':box})
    return out or None


# --- V5.4.1 独立视觉通道:Gemini主(真图实测4.79s/5气泡全对) -> 智谱glm-4.6v-flash备
# (独立队列单路串行+送图前压缩缩放提速,实测原图15.35s) -> dots快链路 -> 本地OCR兜底 -> 原视觉池
# 两通道均冷却/退避/限速间隔,一家429不立即转发冲击另一家。
# 降级为可选备用(不删)。Solar只做文本翻译,不参与看图。密钥只读服务器环境变量
# ZAI_API_KEY/GEMINI_API_KEY,绝不进脚本/前端/日志/健康接口(只报configured布尔)。
# 无密钥时对应通道静默跳过,行为与V5.3一致,不报错。
_ZHIPU_SEM=threading.BoundedSemaphore(max(1,int(os.environ.get('ZAI_CONCURRENCY','1'))))
_GEMINI_SEM=threading.BoundedSemaphore(max(1,int(os.environ.get('GEMINI_CONCURRENCY','1'))))
_CHAN_GATE_LOCK=threading.Lock(); _CHAN_LAST_CALL={}
def _env_key(name):
    v=(os.environ.get(name) or '').strip()
    return v or None
def _channel_snapshot():
    return {
      'gemini':{'configured':bool(_env_key('GEMINI_API_KEY')),'model':os.environ.get('GEMINI_MODEL','gemini-3.8-flash'),'role':'primary','concurrency':max(1,int(os.environ.get('GEMINI_CONCURRENCY','1')))},
      'zhipu':{'configured':bool(_env_key('ZAI_API_KEY')),'model':os.environ.get('ZAI_MODEL','glm-4.6v-flash'),'role':'backup','concurrency':max(1,int(os.environ.get('ZAI_CONCURRENCY','1'))),'image_compress':os.environ.get('ZAI_IMAGE_COMPRESS','1')!='0','image_max_edge':int(os.environ.get('ZAI_IMAGE_MAX_EDGE','1536'))},
      'dots.mocr':{'configured':True,'role':'fast-ocr'},
      'local-ocr':{'configured':True,'role':'offline-fallback','note':'需载体装有rapidocr/opencv,无依赖时自动跳过'},
      'legacy-pool':{'configured':True,'role':'optional-backup','providers':[p[0] for p in VISION_PROVIDERS]},
    }
def _redact(msg):
    out=str(msg or '')
    for name in ('ZAI_API_KEY','GEMINI_API_KEY'):
        k=_env_key(name)
        if k: out=out.replace(k,'***')
    return out[:180]
def _chan_cooling(name):
    with _VISION_LOCK:
        return max(0,int(_VISION_HEALTH.get(name,{}).get('cool_until',0)-time.time()))
def _chan_spacing(name,min_interval):
    """同通道最小调用间隔:免费层限速保护,排队等待而非并发冲击。"""
    if min_interval<=0: return
    while True:
        with _CHAN_GATE_LOCK:
            now=time.time(); last=_CHAN_LAST_CALL.get(name,0)
            wait=last+min_interval-now
            if wait<=0:
                _CHAN_LAST_CALL[name]=now; return
        time.sleep(min(wait,1.0))
_VISION_PROMPT=('Read all visible manga text, including speech bubbles, captions and sound effects. '
    'Do NOT translate. Return ONLY JSON array: [{"text":"exact original text","box":[x1,y1,x2,y2]}]. '
    'Coordinates normalized 0-1000 relative to image width and height. One item per text region; tight boxes. '
    'Preserve original script exactly. Ignore logos, watermarks, page numbers and ads. If no text return [].')
def _zhipu_shrink_image(image_b64,mime):
    """V5.4.1智谱提速:送图前等比缩放+JPEG重压缩,减少视觉token与上传量。
    坐标是0-1000归一化,缩放不影响气泡位置。长条漫(高>2.5倍宽)按宽度限896保字清晰,
    普通页按长边限ZAI_IMAGE_MAX_EDGE(默认1536)。无Pillow/解码失败/压完更大时原图直送,不阻塞。
    ZAI_IMAGE_COMPRESS=0可关;ZAI_IMAGE_JPEG_QUALITY默认82。返回(b64,mime,说明)。"""
    if os.environ.get('ZAI_IMAGE_COMPRESS','1')=='0': return image_b64,mime,'compress-off'
    try:
        import io as _io
        from PIL import Image as _PILImage
        raw=base64.b64decode(image_b64,validate=True)
        im=_PILImage.open(_io.BytesIO(raw)); im.load()
        if getattr(im,'is_animated',False): im.seek(0)
        w,h=im.size
        if w<=0 or h<=0: return image_b64,mime,'bad-dims'
        max_edge=max(640,int(os.environ.get('ZAI_IMAGE_MAX_EDGE','1536')))
        if h>2.5*w:  # 长条漫:限宽不截高,避免小字被压没
            scale=min(1.0,896.0/w)
        else:
            scale=min(1.0,max_edge/float(max(w,h)))
        if scale<1.0:
            im=im.resize((max(1,round(w*scale)),max(1,round(h*scale))),_PILImage.LANCZOS)
        if im.mode in ('RGBA','LA','P'):
            bg=_PILImage.new('RGB',im.size,(255,255,255))
            rgba=im.convert('RGBA'); bg.paste(rgba,mask=rgba.split()[3]); im=bg
        elif im.mode!='RGB': im=im.convert('RGB')
        buf=_io.BytesIO()
        im.save(buf,'JPEG',quality=max(50,min(95,int(os.environ.get('ZAI_IMAGE_JPEG_QUALITY','82')))),optimize=True)
        out=buf.getvalue()
        if len(out)>=len(raw) and scale>=1.0: return image_b64,mime,'kept-original'
        return base64.b64encode(out).decode(),'image/jpeg',f'{w}x{h}->{im.size[0]}x{im.size[1]} {len(raw)//1024}KB->{len(out)//1024}KB'
    except Exception:
        return image_b64,mime,'compress-unavailable'
def _zhipu_ocr_items(image_b64,mime,timeout=16):
    key=_env_key('ZAI_API_KEY')
    if not key: return None  # 未配置:静默跳过
    cool=_chan_cooling('zhipu')
    if cool>0: raise VisionUnavailable(f'智谱通道冷却中，约{cool}秒后恢复',retry_after=cool,detail={'provider':'zhipu','status':429})
    image_b64,mime,_shrink_note=_zhipu_shrink_image(image_b64,mime)  # 队列外压缩,不占单路名额
    if not _ZHIPU_SEM.acquire(timeout=max(1,timeout)):
        raise VisionUnavailable('智谱通道队列忙（单路串行）',retry_after=15,detail={'provider':'zhipu','queue_busy':True})
    try:
        _chan_spacing('zhipu',float(os.environ.get('ZAI_MIN_INTERVAL','1.0')))
        base=(os.environ.get('ZAI_BASE_URL') or 'https://open.bigmodel.cn/api/paas/v4').rstrip('/')
        r=SESSION.post(base+'/chat/completions',json={
            'model':os.environ.get('ZAI_MODEL','glm-4.6v-flash'),
            'messages':[{'role':'user','content':[
                {'type':'text','text':_VISION_PROMPT},
                {'type':'image_url','image_url':{'url':'data:'+mime+';base64,'+image_b64}}]}],
            'temperature':0.1,'max_tokens':6000},
            headers={'Content-Type':'application/json','Authorization':'Bearer '+key,'User-Agent':'manga-translate/1.0'},
            timeout=max(3,timeout))
        if r.status_code in (429,503):
            c=_vh_mark('zhipu',r.status_code,r.headers)
            raise VisionUnavailable(f'智谱通道 {r.status_code}，冷却约{c}秒',retry_after=c,detail={'provider':'zhipu','status':r.status_code})
        if r.status_code>=400: _vh_mark('zhipu',r.status_code,r.headers)
        r.raise_for_status(); _vh_mark('zhipu',200)
        msg=r.json()['choices'][0]['message']
        items=_parse_vision_ocr(msg.get('content')) or _parse_vision_ocr(msg.get('reasoning'))
        if items is None and (msg.get('content') or '').strip()=='[]': return []
        if items is None: _vh_mark('zhipu',502,error='无有效OCR JSON')
        return items
    finally:
        _ZHIPU_SEM.release()
def _gemini_ocr_items(image_b64,mime,timeout=16):
    key=_env_key('GEMINI_API_KEY')
    if not key: return None  # 未配置:静默跳过
    cool=_chan_cooling('gemini')
    if cool>0: raise VisionUnavailable(f'Gemini通道冷却中，约{cool}秒后恢复',retry_after=cool,detail={'provider':'gemini','status':429})
    if not _GEMINI_SEM.acquire(timeout=max(1,timeout)):
        raise VisionUnavailable('Gemini通道队列忙',retry_after=15,detail={'provider':'gemini','queue_busy':True})
    try:
        # 限速间隔:智谱429后不立即转发冲击Gemini,按间隔排队;同图去重由入口任务锁保证
        _chan_spacing('gemini',float(os.environ.get('GEMINI_MIN_INTERVAL','2.0')))
        model=os.environ.get('GEMINI_MODEL','gemini-3.8-flash')
        base=(os.environ.get('GEMINI_BASE_URL') or 'https://generativelanguage.googleapis.com/v1beta').rstrip('/')
        r=SESSION.post(f'{base}/models/{model}:generateContent',json={
            'contents':[{'parts':[{'text':_VISION_PROMPT},
                {'inline_data':{'mime_type':mime,'data':image_b64}}]}],
            'generationConfig':{'temperature':0.1,'maxOutputTokens':6000}},
            headers={'Content-Type':'application/json','x-goog-api-key':key,'User-Agent':'manga-translate/1.0'},
            timeout=max(3,timeout))
        if r.status_code in (429,503):
            c=_vh_mark('gemini',r.status_code,r.headers)
            raise VisionUnavailable(f'Gemini通道 {r.status_code}，冷却约{c}秒',retry_after=c,detail={'provider':'gemini','status':r.status_code})
        if r.status_code>=400: _vh_mark('gemini',r.status_code,r.headers)
        r.raise_for_status(); _vh_mark('gemini',200)
        parts=((r.json().get('candidates') or [{}])[0].get('content') or {}).get('parts') or []
        content=''.join(str(x.get('text') or '') for x in parts if isinstance(x,dict))
        items=_parse_vision_ocr(content)
        if items is None and content.strip()=='[]': return []
        if items is None: _vh_mark('gemini',502,error='无有效OCR JSON')
        return items
    finally:
        _GEMINI_SEM.release()
def _local_ocr_items(raw_image):
    """本地OCR兜底:RapidOCR(载体有依赖才跑,无依赖抛错由调用方跳过)。坐标转0-1000。"""
    dims=_img_dims(raw_image)
    if not dims: return None
    out=ocr_image(raw_image)
    items=[]
    for ln in out.get('lines') or []:
        text=' '.join(str(ln.get('text') or '').split()); box=ln.get('box') or []
        if not text or float(ln.get('score') or 0)<0.45 or len(box)!=4: continue
        if not re.search(r'[A-Za-z0-9\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7a3]',text): continue
        xs=[float(p[0]) for p in box]; ys=[float(p[1]) for p in box]
        nb=[max(0,min(1000,min(xs)/dims[0]*1000)),max(0,min(1000,min(ys)/dims[1]*1000)),
            max(0,min(1000,max(xs)/dims[0]*1000)),max(0,min(1000,max(ys)/dims[1]*1000))]
        if nb[2]-nb[0]<20 or nb[3]-nb[1]<10: continue
        items.append({'text':text,'box':nb})
    return items or None
def _finish_ocr(ocr_items,method,source,target,series_id,chapter_id,page_id,page_index,ctx_prompt,ctx_meta,t0,fallback_reason=''):
    """OCR结果统一走Solar等文本翻译+术语强制+上下文落页;无可用译文返回None继续降级。"""
    if ocr_items is None: return None
    if ocr_items==[]:
        return {'ok':True,'items':[],'no_text':True,'method':method,'ms':round((time.time()-t0)*1000),'note':'图中未识别到文字','fallback_reason':fallback_reason,'context':ctx_meta}
    tr=translate_batch([i['text'] for i in ocr_items],source,target,'ai','漫画',True,ctx_prompt,ctx_meta.get('fingerprint',''))
    items=[{'text':i['text'],'translation':v,'box':i['box']} for i,v in zip(ocr_items,tr['translations'])]
    items=[i for i in items if i['translation'] and i['translation']!=i['text']]
    if not items: return None
    fx,vio=_CONTEXT.enforce(series_id,items)
    _CONTEXT.append_page(series_id,chapter_id,page_id,page_index if isinstance(page_index,int) else None,items)
    return {'ok':True,'items':items,'method':method+'+'+str(tr.get('method')),'ms':round((time.time()-t0)*1000),'fallback_reason':fallback_reason,'context':dict(ctx_meta,glossary_fixed=fx,glossary_violations=vio)}

def _manga_translate_inner(image_b64=None,image_url=None,source='auto',target='zh-CN',series_id=None,chapter_id=None,page_id=None,page_index=None,glossary=None,context=None):
    """AI视觉识别漫画气泡文字+位置+翻译。box为0-1000归一化坐标。"""
    t0=time.time()
    if not image_b64 and image_url:
        image_b64=base64.b64encode(_download_image(image_url)).decode()
    if not image_b64: raise ValueError('image_b64/image_url required')
    if len(image_b64)>12*1024*1024: raise ValueError('image too large, resize first')
    try: _raw_image=base64.b64decode(image_b64, validate=True)
    except Exception: raise ValueError('invalid base64 image')
    if len(_raw_image)>MAX_IMAGE_BYTES: raise ValueError('image too large, resize first')
    _dims=_img_dims(_raw_image)
    if not _dims: raise ValueError('unsupported or invalid image format')
    if _raw_image.startswith(b'\x89PNG\r\n\x1a\n'): mime='image/png'
    elif _raw_image[:2]==b'\xff\xd8': mime='image/jpeg'
    elif _raw_image[:6] in (b'GIF87a',b'GIF89a'): mime='image/gif'
    elif _raw_image[:4]==b'RIFF' and _raw_image[8:12]==b'WEBP': mime='image/webp'
    else: raise ValueError('unsupported image format')
    tgt=LANG_NAMES.get(target,target)
    _ctx_prompt,_ctx_meta=_ctx_prepare(series_id,chapter_id,page_id,page_index,glossary,context)
    _dots_fallback=''; _chan_notes=[]
    # V5.4.1独立通道优先(配了密钥才启用;未配静默跳过不报错):Gemini主 -> 智谱备(压缩提速)
    for _chan_name,_chan_fn,_chan_method in (('gemini',_gemini_ocr_items,'vision-ocr-gemini:'+os.environ.get('GEMINI_MODEL','gemini-3.8-flash')),
                                              ('zhipu',_zhipu_ocr_items,'vision-ocr-zhipu:'+os.environ.get('ZAI_MODEL','glm-4.6v-flash'))):
        if not _env_key('ZAI_API_KEY' if _chan_name=='zhipu' else 'GEMINI_API_KEY'): continue
        if time.time()-t0>38: _chan_notes.append(_chan_name+':总预算不足跳过'); break
        try:
            _ocr=_chan_fn(image_b64,mime,timeout=16)
            _done=_finish_ocr(_ocr,_chan_method,source,target,series_id,chapter_id,page_id,page_index,_ctx_prompt,_ctx_meta,t0,'; '.join(_chan_notes))
            if _done: return _done
            _chan_notes.append(_chan_name+':未返回可用文本/译文')
        except Exception as _chan_exc:
            _chan_notes.append(_chan_name+': '+_redact(_chan_exc))
    if _chan_notes: _dots_fallback='独立通道: '+'; '.join(_chan_notes)[:240]
    try:  # 快链路:dots.mocr识别+坐标 -> 现有智能批量翻译(Solar优先);失败落回视觉轮换
        _ocr=_dots_ocr_items(image_b64,mime)
        if not _ocr: _dots_fallback='dots OCR未返回可用文本/坐标'
        if _ocr:
            _tr=translate_batch([i['text'] for i in _ocr],source,target,'ai','漫画',True,_ctx_prompt,_ctx_meta.get('fingerprint',''))
            _items=[{'text':i['text'],'translation':t,'box':i['box']} for i,t in zip(_ocr,_tr['translations'])]
            _items=[i for i in _items if i['translation'] and i['translation']!=i['text']]
            if _items:
                _fx,_vio=_CONTEXT.enforce(series_id,_items)
                _CONTEXT.append_page(series_id,chapter_id,page_id,page_index if isinstance(page_index,int) else None,_items)
                return {'ok':True,'items':_items,'method':'ocr-dots.mocr+'+str(_tr.get('method')),'ms':round((time.time()-t0)*1000),'context':dict(_ctx_meta,glossary_fixed=_fx,glossary_violations=_vio)}
            _dots_fallback='dots OCR识别到文字，但Solar未产生可用译文'
    except Exception as _dots_exc:
        _dots_fallback=(_dots_fallback+' | ' if _dots_fallback else '')+'dots OCR异常: '+str(_dots_exc)[:180]
    prompt=('Read all visible manga text, including speech bubbles, captions and sound effects. '
            'Do NOT translate. Return ONLY JSON array: [{\"text\":\"exact original text\",\"box\":[x1,y1,x2,y2]}]. '
            'Coordinates normalized 0-1000 relative to image width and height. One item per text region; tight boxes. '
            'Preserve original script exactly. Ignore logos, watermarks, page numbers and ads. If no text return [].')
    # 本地OCR兜底:独立通道与dots全失败时,载体有RapidOCR依赖就本地识别,不让整图直接失败
    if time.time()-t0<=42:
        try:
            _local=_local_ocr_items(_raw_image)
            _done=_finish_ocr(_local,'ocr-local-rapidocr',source,target,series_id,chapter_id,page_id,page_index,_ctx_prompt,_ctx_meta,t0,_dots_fallback)
            if _done: _vh_mark('local-ocr',200); return _done
            _dots_fallback=(_dots_fallback+' | ' if _dots_fallback else '')+'本地OCR未返回可用文本/译文'
        except Exception as _local_exc:
            _dots_fallback=(_dots_fallback+' | ' if _dots_fallback else '')+'本地OCR不可用: '+_redact(_local_exc)[:120]
    # 原视觉池降级为可选备用(不删):前面通道全失败才轮换,且冷却中的不请求
    errors=[]; deadline=t0+55  # 总上限55s(客户端60s),限速快速失败不无限等
    _avail=_vh_available()
    if not _avail:
        _w=_vh_wait_secs()
        raise VisionUnavailable(f'视觉模型全部冷却中，约{_w}秒后自动恢复（dots: {_dots_fallback[:80]}）',retry_after=_w,detail={'vision_health':_vh_snapshot(),'fallback_reason':_dots_fallback})
    # 健康权重排序:权重高优先,同权重轮换起点分摊;冷却中的不请求,不盲轮换烧额度
    _rot=int(t0)%len(_avail); providers=_avail[_rot:]+_avail[:_rot]
    providers=sorted(providers,key=lambda pr:-_VISION_HEALTH[pr[0]]['weight'])
    if True:
     for name,url,model in providers:
         remain=deadline-time.time()
         if remain<3: errors.append('总超时55s'); break
         try:
             r=SESSION.post(url,json={'model':model,'messages':[{'role':'user','content':[
                 {'type':'text','text':prompt},
                 {'type':'image_url','image_url':{'url':'data:'+mime+';base64,'+image_b64}}]}],
                 'temperature':0.1,'max_tokens':6000},
                 headers={'Content-Type':'application/json','User-Agent':'manga-translate/1.0'},timeout=max(3,min(16,remain)))
             if r.status_code in (429,503):
                 _c=_vh_mark(name,r.status_code,r.headers); errors.append(f'{name}:{r.status_code}冷却{_c}s'); continue
             if r.status_code>=400: _vh_mark(name,r.status_code,r.headers)
             r.raise_for_status(); _vh_mark(name,200)
             msg=r.json()['choices'][0]['message']
             ocr_items=_parse_vision_ocr(msg.get('content')) or _parse_vision_ocr(msg.get('reasoning'))
             if ocr_items is None:
                 if (msg.get('content') or '').strip()=='[]':
                     return {'ok':True,'items':[],'no_text':True,'method':f'vision-ocr-{name}:{model}','ms':round((time.time()-t0)*1000),'note':'图中未识别到文字','fallback_reason':_dots_fallback,'context':_ctx_meta}
                 _vh_mark(name,502,error='无有效OCR JSON'); errors.append(f'{name}:无有效OCR JSON'); continue
             tr=translate_batch([i['text'] for i in ocr_items],source,target,'ai','漫画',True,_ctx_prompt,_ctx_meta.get('fingerprint',''))
             items=[{'text':i['text'],'translation':v,'box':i['box']} for i,v in zip(ocr_items,tr['translations'])]
             items=[i for i in items if i['translation'] and i['translation']!=i['text']]
             _fx,_vio=_CONTEXT.enforce(series_id,items)
             _CONTEXT.append_page(series_id,chapter_id,page_id,page_index if isinstance(page_index,int) else None,items)
             return {'ok':True,'items':items,'method':f'vision-ocr-{name}:{model}+'+str(tr.get('method')),'ms':round((time.time()-t0)*1000),'fallback_reason':_dots_fallback,'context':dict(_ctx_meta,glossary_fixed=_fx,glossary_violations=_vio)}
         except Exception as e:
             _vh_mark(name,None,error=str(e)[:120]); errors.append(f'{name}:{str(e)[:70]}')
    _w=_vh_wait_secs()
    raise VisionUnavailable(f'视觉通道限速/不可用，约{_w}秒后自动重试（'+'; '.join(errors[:5])+'）',retry_after=_w,detail={'vision_health':_vh_snapshot(),'errors':errors[:9],'fallback_reason':_dots_fallback})

def manga_translate(image_b64=None,image_url=None,source='auto',target='zh-CN',series_id=None,chapter_id=None,page_id=None,page_index=None,glossary=None,context=None):
    """V5.3入口:同图任务锁去重+结果复用+全局视觉并发信号量。失败不缓存;等待者复用同一结果。"""
    # 先取原始字节算指纹(image_url下载一次,内层不再重复下载)
    if not image_b64 and image_url:
        image_b64=base64.b64encode(_download_image(image_url)).decode()
    if not image_b64: raise ValueError('image_b64/image_url required')
    try: _raw=base64.b64decode(image_b64,validate=True)
    except Exception: raise ValueError('invalid base64 image')
    _ctx_fp=''
    try:
        _p,_m=_ctx_prepare(series_id,chapter_id,page_id,page_index,glossary,context); _ctx_fp=_m.get('fingerprint','')
    except Exception: pass
    fp=_manga_fingerprint(_raw,source,target,_ctx_fp)
    with _MANGA_LOCKS_GUARD:
        hit=_MANGA_RESULT_CACHE.get(fp)
        if hit is not None:
            _MANGA_RESULT_CACHE.move_to_end(fp); out=dict(hit); out['deduped']=True; return out
        lock=_MANGA_LOCKS.setdefault(fp,threading.Lock())
    acquired=lock.acquire(timeout=90)
    if not acquired:
        raise VisionUnavailable('同图任务排队超时，请稍后重试',retry_after=30,detail={'deduped':True})
    try:
        with _MANGA_LOCKS_GUARD:
            hit=_MANGA_RESULT_CACHE.get(fp)
            if hit is not None:
                out=dict(hit); out['deduped']=True; return out
        if not _VISION_SEM.acquire(timeout=45):
            raise VisionUnavailable('视觉通道忙（全局并发已满），请稍后重试',retry_after=30,detail={'vision_busy':True})
        try:
            result=_manga_translate_inner(image_b64,None,source,target,series_id,chapter_id,page_id,page_index,glossary,context)
        finally:
            _VISION_SEM.release()
        if isinstance(result,dict) and result.get('ok'):
            with _MANGA_LOCKS_GUARD:
                _MANGA_RESULT_CACHE[fp]=result
                while len(_MANGA_RESULT_CACHE)>120: _MANGA_RESULT_CACHE.popitem(last=False)
        return result
    finally:
        lock.release()
        with _MANGA_LOCKS_GUARD:
            if _MANGA_LOCKS.get(fp) is lock and not lock.locked(): _MANGA_LOCKS.pop(fp,None)


def translate_google(text, source='auto', target='zh-CN'):
    r = SESSION.get('https://translate.googleapis.com/translate_a/single', params={'client': 'gtx', 'sl': source, 'tl': target, 'dt': 't', 'q': text}, timeout=8)
    r.raise_for_status()
    data = r.json()
    return ''.join(seg[0] for seg in data[0] if seg and seg[0])

def translate_mymemory(text, source='ja', target='zh-CN'):
    src = 'ja' if source in ('auto', '') else source
    r = SESSION.get('https://api.mymemory.translated.net/get', params={'q': text, 'langpair': f'{src}|{target}'}, timeout=8)
    r.raise_for_status()
    return r.json()['responseData']['translatedText']

def _ai_chat(url, model, messages, timeout=28):
    r = SESSION.post(url, json={'model': model, 'messages': messages, 'temperature': 0.2, 'max_tokens': 4000},
                      headers={'Content-Type': 'application/json', 'User-Agent': 'manga-translate/1.0'},
                      timeout=timeout)
    r.raise_for_status()
    content = r.json()['choices'][0]['message']['content'].strip()
    if not content:
        raise ValueError('empty ai reply')
    return content

def translate_ai_batch(texts, source='auto', target='zh-CN', expert='通用', context_prompt=''):
    """整批一次AI请求(编号对齐),逐家轮换;全挂抛错由调用方切谷歌。"""
    tgt = LANG_NAMES.get(target, target)
    _ctx_sys = ('\n' + context_prompt[:3200]) if context_prompt else ''
    def try_one(prov, batch_texts=None):
        batch_texts = texts if batch_texts is None else batch_texts
        numbered = '\n'.join(f'{i + 1}. {t}' for i, t in enumerate(batch_texts))
        messages = [
            {'role': 'system', 'content': f'You are a professional {expert} manga translator. Translate each numbered line into {tgt} naturally and accurately. Preserve character voice, relationship, honorifics, emotion, slang and sound effects. Do not omit or invent meaning. Keep line count and order. Output ONLY numbered translated lines.' + _ctx_sys},
            {'role': 'user', 'content': numbered},
        ]
        name, url, model = prov
        out = _ai_chat(url, model, messages, timeout=22)
        lines = []
        for ln in out.splitlines():
            ln = ln.strip()
            if not ln: continue
            head, sep, rest = ln.partition('. ')
            lines.append(rest.strip() if sep and head.isdigit() else ln)
        lines = lines[:len(batch_texts)]
        if len(lines) < len(batch_texts) or not all(lines): raise ValueError(f'incomplete {len(lines)}/{len(batch_texts)}')
        for src, dst in zip(batch_texts, lines):
            if target.startswith('zh') and len(src) > 12 and not re.search(r'[\u4e00-\u9fff]', dst): raise ValueError('no chinese in result')
            if len(src) > 20 and dst.strip() == src.strip(): raise ValueError('copied source')
            if len(dst) > len(src) * 3 + 60: raise ValueError('result too long')
        return lines, f'ai-{name}:{model}'

    def with_quality_review(result):
        lines, method = result
        # 只对明显可疑的 Solar 输出触发 Qwen3.5-397B 复核，正常句不增加调用成本。
        if method.startswith('ai-kilo-solar') and target.startswith('zh'):
            bad=[]
            for i,(src,dst) in enumerate(zip(texts,lines)):
                src_script = bool(re.search(r'[\u3040-\u30ff\uac00-\ud7a3A-Za-z]',src))
                if not dst.strip() or dst.strip()==src.strip() or (src_script and not re.search(r'[\u4e00-\u9fff]',dst)):
                    bad.append(i)
            if bad:
                try:
                    reviewed, review_method = try_one(AI_PROVIDERS[4], [texts[i] for i in bad])
                    for idx, candidate in zip(bad, reviewed):
                        if candidate and candidate.strip()!=texts[idx].strip(): lines[idx]=candidate
                    method += '+review:' + review_method
                except Exception:
                    method += '+review-unavailable'
        return lines, method
    errors = []
    # Solar优先；2.5秒未返回才启动第二家。executor不阻塞等待慢请求结束。
    ex = ThreadPoolExecutor(max_workers=2)
    f1 = ex.submit(try_one, AI_PROVIDERS[0])
    try:
        try:
            return with_quality_review(f1.result(timeout=2.5))
        except Exception as e:
            errors.append(f'{AI_PROVIDERS[0][0]}: {str(e)[:80]}')
            f2 = ex.submit(try_one, AI_PROVIDERS[1])
            # Solar若仍在跑，第二家先返回即采用；若两家都失败再顺序轮换。
            for f in as_completed([f1, f2], timeout=24):
                try: return with_quality_review(f.result())
                except Exception as e2: errors.append(str(e2)[:80])
    except Exception as e:
        errors.append(str(e)[:80])
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    for prov in AI_PROVIDERS[2:]:
        try: return with_quality_review(try_one(prov))
        except Exception as e: errors.append(f'{prov[0]}: {str(e)[:80]}')
    raise RuntimeError('; '.join(errors))

def _google_joined(texts, source, target):
    # 多句拼一次请求(@@@分隔,实测对齐),10句1请求省9次往返;对不齐抛错走逐句
    joined='\n@@@\n'.join(texts)
    out=translate_google(joined, source, target)
    parts=[x.strip() for x in out.split('@@@')]
    if len(parts)!=len(texts) or not all(parts): raise ValueError('joined misalign')
    return parts
def _google_many(texts, source, target):
    """谷歌批量:优先拼批一次请求,失败逐句并发重试再切MyMemory/AI。"""
    def one(t):
        for attempt in range(2):
            try: return translate_google(t, source, target)
            except Exception:
                if attempt:
                    try: return translate_mymemory(t, source, target)
                    except Exception:
                        if argos_available():
                            try: return argos_translate_batch([t], source, target)[0]
                            except Exception: pass
                        return translate_ai_batch([t], source, target)[0][0]
                time.sleep(0.25)
    if len(texts) == 1: return [one(texts[0])]
    if sum(len(t) for t in texts) < 1800 and not any('@@@' in t for t in texts):
        try: return _google_joined(texts, source, target)
        except Exception: pass
    with ThreadPoolExecutor(max_workers=min(10, len(texts))) as ex:
        return list(ex.map(one, texts))

def _route(text, expert, fine):
    """智能路由:短句谷歌快,长句/漫画小说AI准。"""
    if fine or expert in ('漫画', '小说'): return 'ai'
    return 'ai' if len(text) > 120 else 'google'  # 中句谷歌又快又准,长句才AI(实测批量10句11s->谷歌)

def translate_batch(texts, source='auto', target='zh-CN', engine='auto', expert='通用', fine=False, context_prompt='', context_fingerprint=''):
    t0 = time.time(); texts = [str(t) for t in texts]
    # 去重+服务端缓存:重复句只译一次,命中零耗时
    uniq = list(dict.fromkeys(' '.join(t.split()) for t in texts)); result = {}; miss = []
    for t in uniq:
        if target.startswith('zh') and re.fullmatch(r'[\u4e00-\u9fff\s\d，。！？、；：「」『』（）·…—-]+', t or ' '):
            result[t] = t; continue  # 已是中文不译,省请求防改写
        v = cache_get(_ck(t, source, target, (expert+':ctx'+context_fingerprint) if context_fingerprint else (expert if (engine=='ai' or fine) else ('argos' if engine in ('argos','libre','libretranslate','offline') else 'x'))))
        if v is not None: result[t] = v
        else: miss.append(t)
    methods = []
    if miss:
        if engine in ('argos', 'libre', 'libretranslate', 'offline'):
            groups = {'argos': miss}
        elif engine == 'ai' or fine or context_prompt:
            groups = {'ai': miss, 'google': []}
        elif engine in ('google', 'mymemory'):
            groups = {'ai': [], 'google': miss}
        else:  # auto/smart 智能分流,两路并行
            groups = {'ai': [t for t in miss if _route(t, expert, fine) == 'ai'],
                      'google': [t for t in miss if _route(t, expert, fine) != 'ai']}
        def run_ai(ts):
            try:
                res, method = translate_ai_batch(ts, source, target, expert, context_prompt); return res, method
            except Exception as e:
                return _google_many(ts, source, target), f'fallback:google({str(e)[:60]})'
        def run_g(ts):
            if engine == 'mymemory':
                with ThreadPoolExecutor(max_workers=min(8, len(ts))) as ex:
                    return list(ex.map(lambda t: translate_mymemory(t, source, target), ts)), 'mymemory'
            return _google_many(ts, source, target), 'google'
        def run_argos(ts):
            try:
                if not argos_available(): raise RuntimeError('argos model not on this carrier')
                return argos_translate_batch(ts, source, target), 'argos-offline'
            except Exception as e:
                return _google_many(ts, source, target), f'fallback:google({str(e)[:60]})'
        def run_job(kv):
            return run_ai(kv[1]) if kv[0] == 'ai' else (run_argos(kv[1]) if kv[0] == 'argos' else run_g(kv[1]))
        jobs = [(k, v) for k, v in groups.items() if v]
        if len(jobs) == 2:
            with ThreadPoolExecutor(max_workers=2) as ex:
                outs = list(ex.map(run_job, jobs))
        else:
            outs = [run_job(jobs[0])]
        for (kind, ts), (res, method) in zip(jobs, outs):
            methods.append(method)
            for t, v in zip(ts, res):
                result[t] = v
                if not method.startswith('fallback'): cache_put(_ck(t, source, target, (expert+':ctx'+context_fingerprint) if context_fingerprint else (expert if (engine=='ai' or fine) else ('argos' if engine in ('argos','libre','libretranslate','offline') else 'x'))), v)  # 降级结果不进缓存防污染
    res = [result.get(' '.join(t.split()), t) for t in texts]  # 归一化键对齐,防双空格回原文
    method = '+'.join(methods) if methods else 'cache'
    return {'translations': res, 'translated': res[0] if res else '',
            'engine': 'ai' if any(m.startswith('ai-') for m in methods) else ('argos' if any(m.startswith('argos') for m in methods) else ('cache' if not methods else 'google')),
            'method': method, 'source': source, 'target': target,
            'cached': len(uniq) - len(miss), 'ms': round((time.time() - t0) * 1000),
            'note': f'智能路由({method}),{round((time.time()-t0)*1000)}ms'}

def translate(text, source='auto', target='zh-CN', engine='google', expert='通用', fine=False):
    return translate_batch([text], source, target, engine, expert, fine)

def ocr_image(raw):
    try:
        import numpy as np
        import cv2
        from rapidocr_onnxruntime import RapidOCR
    except Exception as e:
        raise RuntimeError(f'OCR dependencies unavailable on this carrier: {e}')
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError('invalid image')
    result, _ = RapidOCR()(img)
    lines = [{'box': [[float(x), float(y)] for x, y in box], 'text': text, 'score': float(score)} for box, text, score in (result or [])]
    return {'lines': lines, 'text': '\n'.join(x['text'] for x in lines)}

def openai_compat_translate(data):
    """OpenAI兼容垫片:pdf2zh(-next)段落 -> 统一路由AI精翻->谷歌->Argos。
    公式占位符{{vN}}模板化保护+译后集合校验,不齐降级Argos,再不齐回原文如实标注。"""
    msgs=data.get('messages') or []
    text=''
    for m in reversed(msgs):
        c=m.get('content')
        if isinstance(c,str) and c.strip(): text=c; break
        if isinstance(c,list):
            text=' '.join(str(x.get('text','')) for x in c if isinstance(x,dict)); 
            if text.strip(): break
    m=re.search(r'Source Text:\s*(.*?)\s*Translated Text:',text,re.S)
    src=(m.group(1) if m else text).strip()
    holders=sorted(set(re.findall(r'\{\{v\d+\}\}',src)))
    tmp=src
    for i,h in enumerate(holders): tmp=tmp.replace(h,f' [[V{i}]] ')
    def restore(out):
        for i,h in enumerate(holders): out=re.sub(rf'\[\[V{i}\]\]',h,out,flags=re.I)
        return out
    def valid(out): return sorted(set(re.findall(r'\{\{v\d+\}\}',out)))==holders
    out=''; method='empty'
    if tmp:
        try:
            r=translate_batch([tmp],'auto','zh-CN','ai','学术',True); out,method=restore(r['translations'][0]),r['method']
        except Exception as e:
            out,method='',f'error:{str(e)[:60]}'
        if not valid(out):
            try:
                r=translate_batch([tmp],'auto','zh-CN','argos','学术',False); cand=restore(r['translations'][0])
                if valid(cand): out,method=cand,r['method']+'(placeholder-retry)'
            except Exception: pass
        if not valid(out) or not out: out,method=src,'fallback:source(placeholder-lost)'
    return {'id':'xiaoman-shim','object':'chat.completion','model':data.get('model') or 'xiaoman-smart',
            'choices':[{'index':0,'message':{'role':'assistant','content':out},'finish_reason':'stop'}],
            'usage':{'prompt_tokens':len(src),'completion_tokens':len(out),'total_tokens':len(src)+len(out)},
            'method':method}


# ---- v1 任务接口合并(待部署版,2026-12-24):/v1/translate jobs preload,内存任务表重启丢失 ----
import threading as _th, uuid as _uuid
_JOBS={}
def _job_run(jid,data):
    j=_JOBS[jid]; j['status']='running'; j['progress']=10; t0=time.time()
    try:
        r=manga_translate(data.get('image_b64') or data.get('image_base64'),data.get('image_url'),data.get('source_language') or data.get('source','auto'),data.get('target_language') or data.get('target','zh-CN'),data.get('series_id'),data.get('chapter_id'),data.get('page_id'),data.get('page_index'),data.get('glossary'),data.get('context'))
        items=r.get('items') or []
        j['result']={'job_id':jid,'status':'completed','image_url':'/v1/jobs/%s/image'%jid,'image_kind':'original','translations':[{'original':i.get('original') or i.get('text',''),'translated':i.get('translated') or i.get('translation',''),'language':i.get('language'),'confidence':i.get('confidence'),'bbox':i.get('bbox') or i.get('box')} for i in items],'timings':{'total_ms':round((time.time()-t0)*1000),'cache_hit':bool(r.get('cached'))},'method':r.get('method'),'context':r.get('context')}
        j['status']='completed'; j['progress']=100
    except Exception as e:
        j['status']='failed'; j['error']=str(e)[:200]
def _job_submit(data):
    jid=_uuid.uuid4().hex[:16]; _JOBS[jid]={'job_id':jid,'status':'queued','progress':0}
    _th.Thread(target=_job_run,args=(jid,data),daemon=True).start(); return jid

# --- 阅读器内嵌(V5.2):三载体同源 /reader/ 返回PWA,免静态托管;gzip+base64内嵌,载体无文件也通 ---
import gzip as _gzip, base64 as _b64
READER_ASSETS={
 'index.html': (
  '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'
 ),
 'manifest.webmanifest': (
  'H4sIAHbtLGsC/22RT0vDMBjG7/sUIR6t2xS8eBXx5km8iIysDW1Z25Qkk/1hIOiYU1TEHRQPuoEw8LBdhEE3/TLN2n0Lk6biZYfy'
  'ps/vefK+vGkXAKwis2ZTUg+sikk8QuEegBvlahlvI2hIbmFmUjfkLgkUEpO56H4s55/JIBKv30m/Z6TTy2Qwjmf9dLGIF0/JT5RO'
  'Hg1x/yZ5SR5lEde95d3IiGe38exiNfxaja7Ezbv06xYuCz3UVNczjgILeSTAGXFNEjCpnxYAaMtPGqipfAoU2bmtXEp1W1j5IAqa'
  'ucSbIc6cPrJxSVo3G76Xs7BOQ8JwHgA+YjVU9TCUsFMAZ6qzhwJb8ZaztX+UzRIgP0uI6cMyGuoNrJ676SQSL2NwslvcyWzMJLpx'
  'Uf86hPLKuqzGHElcp95/gjvYx+vfgjmI4oqM2JhLpjYCkfn3NFkcQB9zh1hKODw41lKIKPJZnpAdXO5l4+hDvi/c4JmmqpbysVTR'
  'm+kUOr9os16OMwIAAA=='
 ),
 'icon.svg': (
  'H4sIAHbtLGsC/5VTy26cMBTd9yssZ5FWigfbPIapgEUrpd1UqlQpew/YYMkDCLsDk7/Il/S3+hm9hklEJrNIkZF9r8+5HB9fMnus'
  '0XQwrc1x41z/OQjGcdyM4aYb6oBTSgNAYHTUcvzSTTmmiKKYcf/iIqukskVmdCvF8G0QlZatQ7rKMVAmBmiMTss08RwziOapyKzr'
  'etQpZaWbt31Mys50Q45v4n1aKoWDCxi7gO2jeL/AgtcKriqy1xTRdypS83NOdr0otTvleBPGb0Ru4ndR6VXZweLnIEuHRl25Jsfe'
  'Z9RIXTfuHAxwC4wlGCltTI5/D+bjTf3J1/t/np15vXANAot+wDZiNG14SkUUIRj+uhma10e2TdZZMq+/85gbsktQGh1JGjUkohcg'
  'GA8s5hcFIfv4LMV75HU4OTkEKnkMKsGkkINs1bWOWP0oQf0O8h5ERFs23t2DriojX+okIvaNs3CUOGgDVYjoeyOJPVknD3e3P3Vb'
  '34u2Rr++3t5Z0Vpi5aCfSePZsS2luPj75ykL/PeKrNRDaSQqQV24A1UlFGahdxXm7eogFUsSf5YVgXG6ECIaLQS2PvncHT5cNVYy'
  'N5b/9YoP/wBrM654owMAAA=='
 ),
 'sw.js': (
  'H4sIAHbtLGsC/4WSTWvbMBjH7/kU2sk2rArsuJBBKWE95DC2lR7GDpr9OBaW5UySk4510B5K6CEtpaMvlL1R9tYyelgZIWmWLxPH'
  'zreYbCcsMEZPkp7nr//ze/TIiCQgqQS1lVEplcso/tBPPm0lXwZJfxSf/7wf718kN4fxj5PpyU56NYhPv6Wdi7R/OX13Otnanhx1'
  'xoNflWQ0SK8OJnuf4/3zcW9vcnOZvB3EZ7+T3c641y3um9PtUbzTnRx/zaRHnXLc/Zh870+Pr62SHXKp0MryymoNVZGxQUkYEL4k'
  'gDggllr3NFohebJaq9e15JmBy8ZdZFDuwAb2VMCyk75DXZAKt+HFfJ+r9GUsWw3jeaUkgbmYOE6tBVzVqVTAQZjaSCrCMhdA1Qfo'
  'dQkhwG1C1RpXlJk2sT2QOGwCN3NMCytP7+1MbGd+y4yZOZ01S5lWlsvLSZ8217UX5Q3TsqxK6Y31XxBiK9oiCm4h8eGVNGeVfJkJ'
  'H4kwoBKw7kJHsEuZ0n5+lvLRnWoVzbgD0iyiMycHGCgwfQ1m6VoI/YNvM6oRpV4JDW5twAVle4v0xeQiPTUObbT2uG4CFvAyygYV'
  'CaadEKIuWogGoLzQyaGNh7WnBtrcRBEOBW1QnkdZaBNF9VCLmIUEqEjwCtIfuPiFydl1Ono/7u2mw+F4eJg/ogDZDLmzTpU3f8aA'
  'aNi/lWcP6lGVwWeLrpw3tKCZ9/8HqzUzgjsDAAA='
 ),
}
READER_TYPES={'index.html':'text/html; charset=utf-8','manifest.webmanifest':'application/manifest+json; charset=utf-8','icon.svg':'image/svg+xml','sw.js':'text/javascript; charset=utf-8'}
def reader_asset(name):
    raw=READER_ASSETS.get(name)
    return _gzip.decompress(_b64.b64decode(raw)) if raw else None

class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.send_header('Access-Control-Allow-Methods', 'GET,POST,OPTIONS')
        self.end_headers()
        self.wfile.write(body)
    def _send_raw(self, code, body, ctype):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'public, max-age=300')
        self.end_headers()
        self.wfile.write(body)
    def do_OPTIONS(self):
        self._send(200, {'ok': True})
    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == '/reader':
            self.send_response(302); self.send_header('Location','/reader/'); self.end_headers()
        elif u.path.startswith('/reader/'):
            name = u.path[len('/reader/'):] or 'index.html'
            body = reader_asset(name)
            if body is None: self._send(404, {'ok': False, 'error': 'reader asset not found'})
            else: self._send_raw(200, body, READER_TYPES.get(name,'application/octet-stream'))
        elif u.path in ('/', '/health'):
            self._send(200, {'ok': True, 'service': 'manga-translate', 'carrier': CARRIER, 'endpoints': ['/health', '/reader/', '/v1/translate', '/v1/preload', '/v1/jobs/{id}', '/translate', '/ocr', '/manga', '/libretranslate/translate', '/libretranslate/languages', '/libretranslate/detect', '/v1/chat/completions', '/v1/models'], 'pdfmath': 'openai-compat-shim', 'libre_features': ['alternatives','glossary','format-html'], 'ai': [p[0] for p in AI_PROVIDERS], 'smart': True, 'manga': True, 'vision': [p[0] for p in VISION_PROVIDERS], 'argos': argos_available(), 'libretranslate': True, 'cache': len(_CACHE), 'context_memory': True, 'version':'5.4.1', 'vision_health':_vh_snapshot(), 'context_storage': getattr(_CONTEXT,'path','/tmp/xiaoman-context-memory.json')})
        elif u.path in ('/v1/models', '/models'):
            self._send(200, {'object': 'list', 'data': [{'id': 'xiaoman-smart', 'object': 'model', 'owned_by': 'xiaoman'}]})
        elif u.path in ('/libretranslate/languages', '/languages'):
            self._send(200, libre_languages())
        elif u.path.startswith('/v1/glossary/'):
            sid=u.path[len('/v1/glossary/'):]; self._send(200, {'ok':True,'series_id':sid,'glossary':_CONTEXT.get_glossary(sid),'storage':getattr(_CONTEXT,'path','/tmp/xiaoman-context-memory.json')})
        elif u.path.startswith('/v1/context/'):
            parts=u.path[len('/v1/context/'):].split('/',1)
            self._send(200, {'ok':True,'chapter':_CONTEXT.get_chapter(parts[0],parts[1] if len(parts)>1 else ''),'storage':getattr(_CONTEXT,'path','/tmp/xiaoman-context-memory.json')})
        elif u.path.startswith('/v1/jobs/'):
            parts=u.path[len('/v1/jobs/'):].split('/'); j=_JOBS.get(parts[0])
            if not j: self._send(404,{'ok':False,'error':'job not found'})
            elif len(parts)>1 and parts[1]=='result': self._send(200, j.get('result') or {'job_id':parts[0],'status':j['status'],'progress':j['progress']})
            else: self._send(200, {'job_id':parts[0],'status':j['status'],'progress':j['progress'],'error':j.get('error')})
        elif u.path == '/translate' and q.get('text'):
            try:
                self._send(200, translate(q['text'], q.get('source', 'auto'), q.get('target', 'zh-CN'), q.get('engine', 'google'), q.get('expert', '通用'), q.get('fine') in ('1', 'true')))
            except Exception as e:
                self._send(502, {'ok': False, 'error': str(e)})
        else:
            self._send(404, {'ok': False, 'error': 'not found'})
    def do_POST(self):
        u = urlparse(self.path)
        try:
            length = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            self._send(400, {'ok':False,'error':'invalid Content-Length'}); return
        if length < 0 or length > MAX_HTTP_BODY:
            self._send(413, {'ok':False,'error':'request body too large'}); return
        raw = self.rfile.read(length) if length else b''
        if len(raw) != length:
            self._send(400, {'ok':False,'error':'incomplete request body'}); return
        try:
            data = json.loads(raw or b'{}')
            if not isinstance(data,dict): raise ValueError('JSON object required')
        except Exception:
            self._send(400, {'ok':False,'error':'invalid JSON object'}); return
        try:
            if u.path in ('/libretranslate/translate',) or (u.path == '/translate' and 'q' in data):
                if 'q' not in data:
                    self._send(400, {'error': 'q required'}); return
                self._send(200, libre_translate(data['q'], data.get('source', 'auto'), data.get('target', 'zh'), data.get('alternatives', 0), data.get('glossary'), data.get('format', 'text')))
            elif u.path in ('/v1/chat/completions', '/chat/completions'):
                self._send(200, openai_compat_translate(data))
            elif u.path in ('/libretranslate/detect', '/detect'):
                self._send(200, libre_detect(data.get('q', '')))
            elif u.path == '/translate':
                texts = data.get('texts') or ([data['text']] if data.get('text') else None)
                if not texts:
                    self._send(400, {'ok': False, 'error': 'text/texts required'}); return
                _cp,_cm=_ctx_prepare(data.get('series_id'),data.get('chapter_id'),data.get('page_id'),data.get('page_index'),data.get('glossary'),data.get('context'))
                self._send(200, translate_batch(texts, data.get('source', 'auto'), data.get('target', 'zh-CN'), data.get('engine', 'auto'), data.get('expert', '通用'), bool(data.get('fine')), _cp, _cm.get('fingerprint','')))
            elif u.path in ('/ocr', '/manga'):
                result = manga_translate(data.get('image_b64') or data.get('image_base64'), data.get('image_url'), data.get('source', 'auto'), data.get('target', 'zh-CN'), data.get('series_id'), data.get('chapter_id'), data.get('page_id'), data.get('page_index'), data.get('glossary'), data.get('context'))
                self._send(200, result)
            elif u.path == '/v1/translate':
                self._send(202, {'job_id':_job_submit(data),'status':'queued','progress':0})
            elif u.path == '/v1/preload':
                self._send(202, {'job_ids':[_job_submit(pg) for pg in (data.get('pages') or [])[:20]],'status':'queued'})
            elif u.path.startswith('/v1/glossary/'):
                sid=u.path[len('/v1/glossary/'):]
                self._send(200, {'ok':True,'series_id':sid,'glossary':_CONTEXT.put_glossary(sid,data.get('glossary') or data),'storage':getattr(_CONTEXT,'path','/tmp/xiaoman-context-memory.json')})
            elif u.path.startswith('/v1/context/'):
                parts=u.path[len('/v1/context/'):].split('/',1)
                if len(parts)!=2: self._send(400,{'ok':False,'error':'/v1/context/{series_id}/{chapter_id}'}); return
                if isinstance(data.get('glossary'),dict): _CONTEXT.put_glossary(parts[0],data['glossary'])
                self._send(200, {'ok':True,'chapter':_CONTEXT.put_chapter(parts[0],parts[1],data.get('relations'),data.get('style'),data.get('summary')),'storage':getattr(_CONTEXT,'path','/tmp/xiaoman-context-memory.json')})
            else:
                self._send(404, {'ok': False, 'error': 'not found'})
        except VisionUnavailable as e:
            self._send(503, {'ok': False, 'error': str(e), 'retry_after': e.retry_after, 'vision_unavailable': True, 'detail': e.detail})
        except RuntimeError as e:
            self._send(503, {'ok': False, 'error': str(e)})
        except Exception as e:
            self._send(500, {'ok': False, 'error': str(e)})
    def log_message(self, *args):
        pass

if __name__ == '__main__':
    from http.server import ThreadingHTTPServer
    ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8000'))), Handler).serve_forever()
