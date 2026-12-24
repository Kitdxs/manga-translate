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
_DOTS_DOWN_UNTIL=[0]
def _dots_ocr_items(image_b64,mime):
    if time.time()<_DOTS_DOWN_UNTIL[0]: raise RuntimeError('dots.mocr circuit open')
    raw=base64.b64decode(image_b64, validate=True);
    if len(raw)>MAX_IMAGE_BYTES: raise ValueError('image too large')
    dims=_img_dims(raw)
    r=SESSION.post('https://gateway.vlm.run/openai/chat/completions',json={
        'model':'rednote-hilab/dots.mocr','messages':[{'role':'user','content':[
        {'type':'text','text':'Read every speech bubble in this comic image. Return a JSON list of {"bbox":[x1,y1,x2,y2],"text":"..."} entries.'},
        {'type':'image_url','image_url':{'url':'data:'+mime+';base64,'+image_b64}}]}],
        'temperature':0.1,'max_tokens':3000},
        headers={'Content-Type':'application/json','User-Agent':'manga-translate/1.0'},timeout=20)
    if r.status_code==429: _DOTS_DOWN_UNTIL[0]=time.time()+600  # 匿名额度30/hr,熔断10分钟直走视觉轮换
    r.raise_for_status()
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

def manga_translate(image_b64=None,image_url=None,source='auto',target='zh-CN',series_id=None,chapter_id=None,page_id=None,page_index=None,glossary=None,context=None):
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
    _dots_fallback=''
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
        _dots_fallback='dots OCR异常: '+str(_dots_exc)[:180]
    prompt=('Read all visible manga text, including speech bubbles, captions and sound effects. '
            'Do NOT translate. Return ONLY JSON array: [{\"text\":\"exact original text\",\"box\":[x1,y1,x2,y2]}]. '
            'Coordinates normalized 0-1000 relative to image width and height. One item per text region; tight boxes. '
            'Preserve original script exactly. Ignore logos, watermarks, page numbers and ads. If no text return [].')
    errors=[]; deadline=t0+40  # 总上限40s,限速快速失败不无限等
    _rot=int(t0)%len(VISION_PROVIDERS); providers=VISION_PROVIDERS[_rot:]+VISION_PROVIDERS[:_rot]  # 轮换起点分摊限速
    if True:
     for name,url,model in providers:
         remain=deadline-time.time()
         if remain<3: errors.append('总超时40s'); break
         try:
             r=SESSION.post(url,json={'model':model,'messages':[{'role':'user','content':[
                 {'type':'text','text':prompt},
                 {'type':'image_url','image_url':{'url':'data:'+mime+';base64,'+image_b64}}]}],
                 'temperature':0.1,'max_tokens':6000},
                 headers={'Content-Type':'application/json','User-Agent':'manga-translate/1.0'},timeout=max(3,min(16,remain)))
             if r.status_code==429: errors.append(f'{name}:429限速'); continue
             r.raise_for_status()
             msg=r.json()['choices'][0]['message']
             ocr_items=_parse_vision_ocr(msg.get('content')) or _parse_vision_ocr(msg.get('reasoning'))
             if ocr_items is None:
                 if (msg.get('content') or '').strip()=='[]':
                     return {'ok':True,'items':[],'no_text':True,'method':f'vision-ocr-{name}:{model}','ms':round((time.time()-t0)*1000),'note':'图中未识别到文字','fallback_reason':_dots_fallback,'context':_ctx_meta}
                 errors.append(f'{name}:无有效OCR JSON'); continue
             tr=translate_batch([i['text'] for i in ocr_items],source,target,'ai','漫画',True,_ctx_prompt,_ctx_meta.get('fingerprint',''))
             items=[{'text':i['text'],'translation':v,'box':i['box']} for i,v in zip(ocr_items,tr['translations'])]
             items=[i for i in items if i['translation'] and i['translation']!=i['text']]
             _fx,_vio=_CONTEXT.enforce(series_id,items)
             _CONTEXT.append_page(series_id,chapter_id,page_id,page_index if isinstance(page_index,int) else None,items)
             return {'ok':True,'items':items,'method':f'vision-ocr-{name}:{model}+'+str(tr.get('method')),'ms':round((time.time()-t0)*1000),'fallback_reason':_dots_fallback,'context':dict(_ctx_meta,glossary_fixed=_fx,glossary_violations=_vio)}
         except Exception as e:
             errors.append(f'{name}:{str(e)[:70]}')
    raise RuntimeError('视觉通道限速/不可用，请隔1分钟点漫画翻译重试（'+'; '.join(errors[:5])+'）')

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
  'MHCuzP6Xlf8DFpKiPsMyAAA='
 ),
 'manifest.webmanifest': (
  'H4sIAHPgLGsC/21QT0vDMBT/KiMerW7Fi3gV8ebJm8iIaWyLbVKSTPaHgqBjTlERd1A86AbCwMN2EQbd9Ms0a/ctTFKVHTy99/v3'
  '3kta4AiiE5fRGnGqiAaUga0SWKmgyrG9CawScDBHzI+ET4lW5Ggq22/z6XvWS+TzZ9btWPn4POsN00k3n83S2UP2leSje0vevii9'
  'rFpV5GVnfjOw0sl1Ojlb9D8Wgwt59ar8ZoPPowA29HQuIHFgQAnWgo8o4Yo+aIGoxiLKsfZA0tAi95uYL2OGNNKZdX7qako0IpPw'
  'Q+jisiJX62EA4kMlBZC4Wmp6a9t72ktgaLxyfDdP+sX7Fo/tfJTIp6GZj2gxbd0gjzJR/S9kVAGVWmPBn194OMRL/2tX7A0bFZMg'
  'w1UVcLFQUgtA9PvXJhli4VFHw92dfU1EkMGQG6vwRWAOKBq9B9eFIXRV+OcGXeI4/gaAfdRo7QEAAA=='
 ),
 'icon.svg': (
  'H4sIAHPgLGsC/12QTW7DIBCF9z0FGm/ahYN/4qqqwItueg7bgI2EIQIa3N6iJ+m1eowOcbJoFmh4M2+ePmDhPJNtNTZwWGI8vVKa'
  'Ujqk9uD8TJuqqig6gJy1TG9u41CRinR1kw/0TEgVema0lYN/94PQ0kaiBQdc2Wp0A/ncy9ZwqFFdSs9CdCfilAoyXsZZl5MzznMo'
  'uvFlUgrona2+s43Hbtxt9D8BNnYwL6dIkhZx4ZCBySL1vMSr8PicOl+UNobDhzePxfyU86LcIsFp0z0jMoe2RUTlbCyD/pLYP6LO'
  'pnKw05JhVi2EkbeoQiHXvqCGVRuMCIMNZZBe3wbpijI6I6D//flmNCciO354//AHR2VMfZkBAAA='
 ),
 'sw.js': (
  'H4sIAHPgLGsC/4WSTWvbMBjH7/kU2sk2rAq7LmRQSlgPOYxtpYexg2Y/joVlOZPkpGMdtIcSekhL6egLZW+UvbWMHlZGSJrly8Sx'
  '8y0m2wkLjNGTpOf56//8Hj0yIglIKkFtZVRK5TKKP/STT1vJl0HSH8XnP+/H+xfJzWH842R6spNeDeLTb2nnIu1fTt+dTra2J0ed'
  '8eBXJRkN0quDyd7neP983Nub3Fwmbwfx2e9ktzPudYv75nR7FO90J8dfM+lRpxx3Pybf+9Pja6tkh1wqtLK8slpDVWRsUBIGhC8J'
  'IA6IpdY9jVZInqzW6nUteWbgsnEXGZQ7sIE9FbDspO9QF6TCbXgx3+cqfRnLVsN4XilJYC4mjlNrAVd1KhVwEKY2koqwzAVQ9QF6'
  'XUIIcJtQtcYVZaZNbA8kDpvAzRzTwsrTezsT25nfMmNmTmfNUqaV5fJy0qfNde1FecO0LKtSemP9F4TYiraIgltIfHglzVklX2bC'
  'RyIMqASsu9AR7FKmtJ+fpXx0p1pFM+6ANIvozMkBBgpMX4NZuhZC/+DbjGpEqVdCg1sbcEHZ3iJ9MblIT41DG609rpuABbyMskFF'
  'gmknhKiLFqIBKC90cmjjYe2pgTY3UYRDQRuU51EW2kRRPdQiZiEBKhK8gvQHLn5hcnadjt6Pe7vpcDgeHuaPKEA2Q+6sU+XNnzEg'
  'GvZv5dmDelRl8NmiK+cNLWjm/f8BWGvsWjsDAAA='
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
            self._send(200, {'ok': True, 'service': 'manga-translate', 'carrier': CARRIER, 'endpoints': ['/health', '/reader/', '/v1/translate', '/v1/preload', '/v1/jobs/{id}', '/translate', '/ocr', '/manga', '/libretranslate/translate', '/libretranslate/languages', '/libretranslate/detect', '/v1/chat/completions', '/v1/models'], 'pdfmath': 'openai-compat-shim', 'libre_features': ['alternatives','glossary','format-html'], 'ai': [p[0] for p in AI_PROVIDERS], 'smart': True, 'manga': True, 'vision': [p[0] for p in VISION_PROVIDERS], 'argos': argos_available(), 'libretranslate': True, 'cache': len(_CACHE), 'context_memory': True, 'context_storage': getattr(_CONTEXT,'path','/tmp/xiaoman-context-memory.json')})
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
        except RuntimeError as e:
            self._send(503, {'ok': False, 'error': str(e)})
        except Exception as e:
            self._send(500, {'ok': False, 'error': str(e)})
    def log_message(self, *args):
        pass

if __name__ == '__main__':
    from http.server import ThreadingHTTPServer
    ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8000'))), Handler).serve_forever()
