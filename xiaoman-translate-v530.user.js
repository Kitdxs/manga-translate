// ==UserScript==
// @name         小满翻译v5.3
// @namespace    xiaoman
// @version      5.3.0
// @description  整章预读、当前屏优先、多载体并行(可自定义后端)、图像预处理(灰度对比度黑底反转)、OCR防乱码高置信临时层+AI视觉精修、气泡贴合不挡图、只译阅读页大图、段落双语主题/划词自动译/输入框翻译/敏感脱敏/长按段落/双语字幕/EPUB,语言包按需下载缓存/气泡去重防重叠/客户端OCR默认关可开/悬浮球不锁滑动,快捷键Alt+T/Alt+H/Alt+I,Noctra开源思路:三载体/字幕文件译/视频截帧/图片查看器/字体选择/台词灵感/片名解析找字幕,M3MONs融合:嵌字样式,Libre-Manga-Translator融合(AGPL-3.0-or-later,公开源码):拟声词门控/擦字填充/气泡编辑/系列术语表,Koharu思路精简版(MIT OR Apache-2.0,借思路自研):竖排嵌字/校对改译/阅读顺序/导出本页/项目存档,Kites融合(GPL-3.0-or-later):字色匹配/气泡扩容/长按看原图/注音过滤/整章ZIP导出/裁剪翻译
// @match        *://*/*
// @match        file:///*
// @grant        none
// ==/UserScript==
/*
 * 小满翻译 V5.3 — 视觉熔断/全局任务锁/图片智能过滤端到端修复版(Kites融合保留)(旧版功能全部保留)
 * 融合 Kites (https://github.com/Unheat/Kites, GPL-3.0-or-later,
 * Copyright Kites contributors; 上游 manga-image-translator/Cotrans GPL-3.0、
 * InpaintWeb GPL-3.0、xianscan-rust MIT、PaddleOCR Apache-2.0 等见其
 * THIRD_PARTY_NOTICES.md) 的字色匹配/气泡扩容/Peek/注音过滤/ZIP导出/裁剪翻译
 * 功能设计,浏览器端自研实现,未复制其整包、未用其模型权重/非商用字体/云池。
 * 修改日期:2026-12-24。GPLv3 第13条允许与 AGPLv3 合并,整体 AGPL-3.0-or-later。
 * 借 Koharu (https://github.com/koharu-rs/koharu, MIT OR Apache-2.0,
 * Copyright (c) 2025-2026 Mayo Takanashi and Koharu contributors) 的
 * 竖排CJK排版/校对/阅读顺序/导出/项目存档思路,浏览器端自研精简实现,
 * 未复制其代码、未用其模型权重;桌面GPU流水线不塞进手机脚本。
 * 本版融合 Libre Manga Translator (https://github.com/Mardhianto/Libre-Manga-Translator)
 * 的功能设计:文字脚本/拟声词门控、擦字快阶梯(填充级)、气泡编辑器、系列术语表。
 * Copyright (C) 2026 Libre Manga Translator; Copyright (C) 2026 小满翻译 contributors.
 * 本程序为自由软件:按 GNU Affero General Public License v3 或更新版本
 * (AGPL-3.0-or-later) 发布;完整对应源码公开,见 https://www.gnu.org/licenses/agpl-3.0.html
 * 无任何担保。旧版功能代码全部保留,未删除。
 */
(function () {
  'use strict';
  // V5.3脚本单例保护:重复注入(多入口/旧版残留)只跑一份,防重复任务与双悬浮球
  if(window.__xmTranslateSingleton)return;
  window.__xmTranslateSingleton='5.3.0';
  if(document.getElementById('xm-fab'))return;
  // 双载体端点：部署后填真实地址，哪个不行自动切另一个
  // 自定义后端:设置里填,多个用 | 分割,只收https(本地http://localhost除外),去尾斜杠去重;空=默认双载体
  const DEFAULT_EPS = [
    'https://manga-translate-pied.vercel.app',
    'https://manga-translate-production.up.railway.app',
    'https://manga-translate-w7vi.onrender.com' // Render第三载体(免费,休眠唤醒约1分钟,探活自动跳过)
  ];
  function parseEps(raw){
    const list=String(raw||'').split('|').map(x=>x.trim().replace(/\/+$/,''))
      .filter(x=>/^https:\/\/[^\s]+$/i.test(x)||/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/i.test(x));
    return [...new Set(list)];
  }
  const CUSTOM_EPS = parseEps(localStorage.getItem('xm-custom-ep')||'');
  const ENDPOINTS = CUSTOM_EPS.length ? CUSTOM_EPS : DEFAULT_EPS;
  let epIdx = 0;
  const epHealthy = ENDPOINTS.map(()=>true), epAt = ENDPOINTS.map(()=>0), epMs = ENDPOINTS.map(()=>9999);
  const safeStore=(k,fallback)=>{try{const v=JSON.parse(localStorage.getItem(k)||'null');return v&&typeof v==='object'?v:fallback;}catch(e){return fallback;}};
  const cache = safeStore('xm-tr-cache',{});
  let cacheT=null; const saveCache = () => { clearTimeout(cacheT); cacheT=setTimeout(()=>{ try { const ks=Object.keys(cache); if(ks.length>1500) ks.slice(0,ks.length-1500).forEach(k=>delete cache[k]); localStorage.setItem('xm-tr-cache', JSON.stringify(cache)); } catch (e) {} },600); }; // 防抖落盘不卡滑动
  const queue = []; let running = 0; const MAXC = 2; // 后台队列，滑动不取消
  let doneImgs = new WeakSet(), queuedImgs = new WeakSet(); const imgDoneSrc = new WeakMap(); let mangaConfigVersion=0;
  // 自选配置：目标/源语言、范围、自动翻译、本站开关，存localStorage
  const cfg = Object.assign({target:'zh-CN',source:'auto',scope:'page',auto:false,simple:false,fine:false,expert:'通用',bilingual:false,adblock:true,antijump:true,dualTheme:'underline',font:'noto',selAuto:true,inputTr:true,mask:true,longPress:true,clientOcr:false,typeset:false,sfxGate:true,eraseFill:false,bubbleEdit:false,vertical:false,proof:false,orderBadge:false,colorMatch:false,bubbleFit:false,peek:false,furigana:true},
    JSON.parse(localStorage.getItem('xm-cfg')||'{}'),
    (JSON.parse(localStorage.getItem('xm-site-cfg')||'{}')[location.hostname]||{})); // 整站记忆:本站配置覆盖全局
  const saveCfg=()=>{try{localStorage.setItem('xm-cfg',JSON.stringify(cfg));const m=JSON.parse(localStorage.getItem('xm-site-cfg')||'{}');m[location.hostname]={target:cfg.target,source:cfg.source,scope:cfg.scope,auto:cfg.auto,expert:cfg.expert,bilingual:cfg.bilingual,adblock:cfg.adblock,antijump:cfg.antijump,dualTheme:cfg.dualTheme,font:cfg.font,selAuto:cfg.selAuto,inputTr:cfg.inputTr,mask:cfg.mask,longPress:cfg.longPress,clientOcr:cfg.clientOcr};localStorage.setItem('xm-site-cfg',JSON.stringify(m));}catch(e){}};
  const siteOff=()=>{try{return (JSON.parse(localStorage.getItem('xm-site-off')||'[]')).includes(location.hostname);}catch(e){return false;}};
  const setSiteOff=off=>{try{let a=JSON.parse(localStorage.getItem('xm-site-off')||'[]');
    a=off?[...new Set([...a,location.hostname])]:a.filter(h=>h!==location.hostname);
    localStorage.setItem('xm-site-off',JSON.stringify(a));}catch(e){}};
  const enabled=()=>!siteOff();
  let showingOriginal=false,hasTranslated=false;

  async function health(i, force) {
    if (!force && Date.now()-epAt[i] < 20000) return epHealthy[i]; // 健康缓存20s,不再每次翻译先探活
    const t0 = performance.now();
    try {
      const c = new AbortController(); const t = setTimeout(() => c.abort(), 4000);
      const r = await fetch(ENDPOINTS[i] + '/health', { signal: c.signal }); clearTimeout(t);
      epHealthy[i] = r.ok; epAt[i]=Date.now(); if(r.ok) epMs[i]=performance.now()-t0; return r.ok;
    } catch (e) { epHealthy[i] = false; epAt[i]=Date.now(); return false; }
  }
  async function pickEndpoint() {
    if (epHealthy[epIdx] && Date.now()-epAt[epIdx] < 20000) return ENDPOINTS[epIdx];
    const ok = await Promise.all(ENDPOINTS.map((_,i)=>health(i))); // 多端并行探活选快的
    let best=-1;
    ok.forEach((v,i)=>{ if(v&&(best<0||epMs[i]<epMs[best])) best=i; });
    if (best<0) return null;
    epIdx = best;
    return ENDPOINTS[epIdx];
  }
  setInterval(() => { ENDPOINTS.forEach((_,i)=>health(i)); }, 30000); // 通道健康检查

  async function api(path, body, tries, timeoutMs, maxAttempts, extSignal, epForce) {
    tries = tries || 0; maxAttempts = maxAttempts || Math.min(4, ENDPOINTS.length+1);
    timeoutMs = timeoutMs || 20000; // 默认20秒:2.5-4秒必超时(AI/视觉实测1-16秒),快靠服务端拼批竞速不靠掐超时
    let useIdx = epForce!=null ? ((epForce%ENDPOINTS.length)+ENDPOINTS.length)%ENDPOINTS.length : null;
    let base;
    if (useIdx!=null) base = ENDPOINTS[useIdx];
    else { base = await pickEndpoint(); useIdx = epIdx; }
    if (!base) throw new Error('载体不可用');
    try {
      const c = new AbortController(); const t = setTimeout(() => c.abort(), timeoutMs);
      const onAbort=()=>c.abort(); if(extSignal){ if(extSignal.aborted)c.abort(); else extSignal.addEventListener('abort',onAbort,{once:true}); }
      const r = await fetch(base + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: c.signal }); clearTimeout(t);
      if(extSignal)extSignal.removeEventListener('abort',onAbort);
      if (!r.ok) { let msg='HTTP '+r.status,j=null; try{j=await r.json(); if(j.error)msg=j.error;}catch(_){} const e=new Error(msg); e.status=r.status; if(j){e.retryAfter=j.retry_after;e.visionUnavailable=!!j.vision_unavailable;e.detail=j.detail;} throw e; }
      return r;
    } catch (e) {
      if(extSignal && extSignal.aborted) throw new Error('已取消');
      if(e.name==='AbortError') e=new Error('超时（'+Math.round(timeoutMs/1000)+'秒上限），点漫画翻译重试');
      if(e.visionUnavailable) throw e; // V5.3:视觉全限流503不切载体重耗额度,按retry_after等待
      if(e.status===503&&!(tries<1&&ENDPOINTS.length>1)) throw e; // 非视觉503先换另一载体试一次
      epHealthy[useIdx] = false; epAt[useIdx]=0;
      if (tries + 1 < maxAttempts && ENDPOINTS.length>1) {
        const next=(useIdx+1)%ENDPOINTS.length; epIdx=next;
        await new Promise(s => setTimeout(s, 250 * (tries + 1)));
        return api(path, body, tries + 1, timeoutMs, maxAttempts, extSignal, next); // 换下一载体重试(含指定载体失败时)
      }
      throw e;
    }
  }
  async function gtx(text,src,tgt) { // 谷歌免费直连兜底(8秒超时防挂死)
    const c=new AbortController(); const t=setTimeout(()=>c.abort(),8000);
    try{
      const r = await fetch('https://translate.googleapis.com/translate_a/single?client=gtx&sl='+encodeURIComponent(src||cfg.source)+'&tl='+encodeURIComponent(tgt||cfg.target)+'&dt=t&q=' + encodeURIComponent(text),{signal:c.signal});
      const j = await r.json(); return j[0].map(s => s[0]).join('');
    } finally { clearTimeout(t); }
  }
  async function translateTextsRaw(texts,src,tgt) {
    const ck=t=>src+'>'+tgt+':'+t;
    const miss = [...new Set(texts.filter(t => !cache[ck(t)]))]; // 去重,重复句只译一次
    if (miss.length) {
      try {
        const eng = localStorage.getItem('xm-engine') || 'auto';
        if (eng==='ai' || cfg.fine) { // AI翻译/精翻：双载体AI引擎优先，失败多引擎交叉取优
          try {
            const r = await api('/translate', { texts: miss, source: src, target: tgt, engine:'ai', expert:cfg.expert, fine:true },0,30000); // AI精翻上限30秒
            const j = await r.json();
            if (!j.translations || j.translations.some(x=>!x)) throw new Error('ai empty');
            miss.forEach((t,i)=>cache[ck(t)]=j.translations[i]);
          } catch(_ai) {
            for (const t of miss) {
              const cands=[];
              try{cands.push(await gtx(t,src,tgt));}catch(_){}
              try{const r=await api('/translate',{texts:[t],source:src,target:tgt,engine:'mymemory'},0,12000);const j=await r.json();if(j.translations&&j.translations[0])cands.push(j.translations[0]);}catch(_){}
              const best=cands.filter(x=>x&&x!==t).sort((a,b)=>b.length-a.length)[0]; if(best)cache[ck(t)]=best;
            }
          }
        } else { // auto=服务端智能路由;分片40句三路并行,单片失败只兜底该片不拖垮整批
          const chunks=[]; for(let i=0;i<miss.length;i+=40) chunks.push(miss.slice(i,i+40));
          let ci=0; const worker=async()=>{ while(ci<chunks.length){ const ch=chunks[ci++];
            try{
              const r = await api('/translate', { texts: ch, source: src, target: tgt, engine: eng, expert: cfg.expert },0,20000);
              const j = await r.json(); ch.forEach((t,i)=>{ if(j.translations&&j.translations[i]&&j.translations[i]!==t) cache[ck(t)]=j.translations[i]; });
            }catch(e){ // 该片谷歌直连兜底(并行限3),失败不缓存原文留待重试
              let gi=0; const gw=async()=>{while(gi<ch.length){const t=ch[gi++];if(cache[ck(t)])continue;
                try{const v=await gtx(t,src,tgt);if(v&&v!==t)cache[ck(t)]=v;}catch(_){}}};
              await Promise.all([gw(),gw(),gw()]);
            } } };
          await Promise.all([worker(), worker(), worker()]);
        }
      } catch (e) {
        let gi=0; const gw=async()=>{while(gi<miss.length){const t=miss[gi++];if(cache[ck(t)])continue;
          try{const v=await gtx(t,src,tgt);if(v&&v!==t)cache[ck(t)]=v;}catch(_){}}};
        await Promise.all([gw(),gw(),gw()]);
      }
      saveCache();
    }
    const gl=JSON.parse(localStorage.getItem('xm-glossary')||'{}');return texts.map(t=>{let v=cache[ck(t)]||t;Object.entries(gl).forEach(([a,b])=>{if(v.includes(a))v=v.split(a).join(b);});return v;});
  }
  // 敏感信息脱敏(借鉴思路自研):邮箱/身份证/手机号/长银行卡号先换占位符再发翻译,译后还原;缓存里也只有占位符版
  function maskSensitive(t){
    const vals=[];
    const put=v=>{vals.push(v);return '⟦XM'+(vals.length-1)+'⟧';};
    let out=String(t)
      .replace(/[\w.+-]+@[\w-]+(\.[\w-]+)+/g,put)
      .replace(/\b\d{17}[\dXx]\b/g,put)
      .replace(/\b1[3-9]\d{9}\b/g,put)
      .replace(/\b\d[\d -]{11,24}\d\b/g,m=>{const d=m.replace(/\D/g,'');return d.length>=12&&d.length<=19?put(m):m;});
    return {text:out,vals};
  }
  function unmaskSensitive(t,vals){
    return String(t).replace(/⟦\s*XM(\d+)\s*⟧/g,(m,i)=>vals[+i]!=null?vals[+i]:m);
  }
  async function translateTexts(texts,opts){
    const src=(opts&&opts.source)||cfg.source, tgt=(opts&&opts.target)||cfg.target;
    if(!cfg.mask)return translateTextsRaw(texts,src,tgt);
    const masked=texts.map(maskSensitive);
    const out=await translateTextsRaw(masked.map(m=>m.text),src,tgt);
    return out.map((v,i)=>unmaskSensitive(v,masked[i].vals));
  }

  function enqueue(job) { queue.push(job); pump(); }
  async function pump() {
    while (running < MAXC && queue.length) {
      const job = queue.shift(); running++;
      job().catch(() => {}).finally(() => { running--; pump(); });
    }
  }

  // 漫画图：整章预读+当前屏优先+双载体并行+客户端OCR快速层+AI视觉精修
  let mangaMode=false;
  const mangaCache=safeStore('xm-manga-cache',{});
  let saveT=null;
  const saveMangaCache=()=>{clearTimeout(saveT);saveT=setTimeout(()=>{try{const ks=Object.keys(mangaCache);if(ks.length>200)ks.slice(0,ks.length-200).forEach(k=>delete mangaCache[k]);localStorage.setItem('xm-manga-cache',JSON.stringify(mangaCache));}catch(e){}},800);};
  function ensureWrap(img){
    let wrap=img.closest('.xm-wrap');
    if(!wrap){wrap=document.createElement('div');wrap.className='xm-wrap';
      wrap.style.cssText='position:relative;display:block;line-height:0';
      img.parentNode.insertBefore(wrap,img);wrap.appendChild(img);}
    return wrap;
  }
  // 乱码过滤:符号占比高/无元音的英文串/重复字符/译文无中文(目标中文时)一律不显示
  function garbled(t){
    t=(t||'').trim(); if(t.length<2)return true;
    if(/[\uFFFD\u25A1]{2,}/.test(t))return true;
    const sym=(t.match(/[^\p{L}\p{N}\s.,!?'"，。！？、…—:：;；()（）\-]/gu)||[]).length;
    if(sym/t.length>0.28)return true;
    if(/(.)\1{5,}/.test(t))return true;
    const words=t.match(/[A-Za-z]{3,}/g)||[];
    const noVowel=words.filter(w=>!/[aeiouAEIOU]/.test(w)).length;
    if(words.length&&noVowel===words.length)return true; // 全无元音=OCR乱码
    if(words.length>=2&&noVowel/words.length>0.6)return true; // 多数词无元音=乱码混排
    const alpha=(t.match(/\p{L}/gu)||[]).length;
    if(alpha/t.length<0.48)return true; // 不要求英文字母:中文译文/日文原文不能误杀
    return false;
  }
  function saneItem(it){
    if(!it||garbled(it.text)||garbled(it.translation))return false;
    if(cfg.target.startsWith('zh')&&!/[\u4e00-\u9fff]/.test(it.translation)&&/[A-Za-z]{3,}/.test(it.text))return false;
    const b=it.box; if(!b||b.length!==4)return false;
    const w=b[2]-b[0],h=b[3]-b[1];
    if(w<28||h<14)return false;                 // 太小多半误检
    if(w>880&&h>520)return false;               // 整图大框=幻觉,不挡图
    if(w/Math.max(1,h)>12||h/Math.max(1,w)>12)return false; // 极端细长噪点框(mobile版)
    if(it.translation.length>Math.max(95,w*h/820))return false; // 框小字多=乱码堆叠
    return true;
  }
  // 气泡去重防重叠(mobile版):IoU>0.35或同文近位只留译文更全的一条
  function boxIoU(a,b){const x0=Math.max(a[0],b[0]),y0=Math.max(a[1],b[1]),x1=Math.min(a[2],b[2]),y1=Math.min(a[3],b[3]);
    if(x1<=x0||y1<=y0)return 0;const inter=(x1-x0)*(y1-y0);
    return inter/(Math.max(1,(a[2]-a[0])*(a[3]-a[1]))+Math.max(1,(b[2]-b[0])*(b[3]-b[1]))-inter);}
  function rectsOverlap(a,b){return !(a.right<=b.left||a.left>=b.right||a.bottom<=b.top||a.top>=b.bottom);}
  function dedupeItems(items){const kept=[];
    for(const it of items){if(!saneItem(it))continue;
      const i=kept.findIndex(k=>boxIoU(k.box,it.box)>0.35||(k.text.trim()===it.text.trim()&&Math.abs(k.box[1]-it.box[1])<45));
      if(i===-1)kept.push(it);
      else if((it.translation||'').length>=(kept[i].translation||'').length)kept[i]=it;}
    return kept;}
  // --- V5.3 图片智能过滤+全局URL任务锁+阶段状态 ---
  const XM_STAGE={queued:'排队',loading:'加载图片',ocr:'识别',translate:'翻译',erase:'擦字',typeset:'排版',done:'完成',failed:'失败',waiting:'等待恢复',filtered:'已过滤',cancelled:'已取消'};
  const mangaTasks=new Map(); // 全局URL->task,滚动/点击/加载/观察器多入口同图只一任务
  const mangaStage=new WeakMap();
  function setStage(img,stage,detail){
    mangaStage.set(img,{stage,detail:detail||'',at:Date.now()});
    try{img.dataset.xmStage=stage;}catch(e){}
    const b=document.getElementById('xm-badge');
    if(b&&(stage==='waiting'||stage==='failed')){b.title=(XM_STAGE[stage]||stage)+(detail?('：'+detail):'');}
    if(typeof mangaLog==='function'&&stage!=='queued')mangaLog(img,'stage',stage,(XM_STAGE[stage]||stage)+(detail?(' · '+detail):''));
  }
  function imgResourceKind(im){
    const u=String((im&&(im.currentSrc||im.src))||'').toLowerCase();
    const name=u.split(/[?#]/)[0].split('/').pop()||'';
    if(/bg[_-]?transparency|transparent|placeholder|blank|spacer|pixel|tracking|beacon|favicon|sprite|icon|logo|avatar|badge|loading|1x1/.test(name))return 'placeholder';
    if(/\.(svg|ico)(\?|$)/.test(u))return 'icon';
    const cls=String(im.className||'')+' '+String(im.id||'')+' '+String(im.getAttribute&&im.getAttribute('role')||'');
    if(/background|bg-|icon|logo|avatar|sprite|placeholder/i.test(cls))return 'background';
    return 'content';
  }
  function isJunkImg(im){
    if(!im)return true;
    const nw=im.naturalWidth||0,nh=im.naturalHeight||0,dw=im.clientWidth||0,dh=im.clientHeight||0;
    if(imgResourceKind(im)!=='content')return true; // bg_transparency/透明占位/图标/追踪像素
    if(nw>0&&nh>0&&(nw<200||nh<80||nw*nh<60000))return true; // 小图标/条
    if(dw>0&&dh>0&&(dw<120||dh<40))return true;
    if(nw>0&&nh>0&&Math.max(nw,nh)/Math.max(1,Math.min(nw,nh))>12)return true; // 极端条幅
    return false;
  }
  async function isTransparentImg(im){
    // 采样透明度:跨域污染时返回false不误杀;透明占比>92%判占位图
    try{
      if(!im.naturalWidth)return false;
      const cv=document.createElement('canvas');cv.width=48;cv.height=Math.max(1,Math.round(48*im.naturalHeight/im.naturalWidth));
      const cx=cv.getContext('2d');cx.drawImage(im,0,0,cv.width,cv.height);
      const d=cx.getImageData(0,0,cv.width,cv.height).data;let tr=0,n=0;
      for(let k=3;k<d.length;k+=16){n++;if(d[k]<16)tr++;}
      return n>0&&tr/n>0.92;
    }catch(e){return false;}
  }
  function classifyLoadError(e,src){
    const m=String(e&&e.message||e||'');
    if(/cors|cross-origin|tainted|security/i.test(m))return {kind:'cors',label:'跨域限制',retry:false};
    if(/403|forbidden|hotlink|referer/i.test(m))return {kind:'hotlink',label:'防盗链',retry:false};
    if(/404|not found/i.test(m))return {kind:'notfound',label:'图片不存在',retry:false};
    if(/abort|timeout/i.test(m))return {kind:'timeout',label:'加载超时',retry:true};
    if(/load failed|failed to fetch|network/i.test(m))return {kind:'network',label:'网络/跨域加载失败',retry:true};
    return {kind:'unknown',label:m.slice(0,60)||'加载失败',retry:true};
  }
  // 只译阅读页大图:封面/列表缩略图(显示宽<屏宽65%)不译;显式选图工具不受限
  function isReadingImg(im){
    if(isJunkImg(im))return false;
    const dw=im.clientWidth||0,dh=im.clientHeight||0;
    if(dw<innerWidth*0.65)return false;
    if(dh>0&&dh<innerHeight*0.28&&dw<innerWidth*0.85)return false; // 横幅/条图
    const a=im.closest('a');
    if(a&&dw<innerWidth*0.8&&(a.textContent||'').trim().length>4)return false; // 带标题的封面卡片
    return true;
  }
  // Libre融合(AGPL-3.0-or-later):系列术语表(人名/称呼一致),存localStorage,译文后处理替换
  const glossary=()=>{try{return JSON.parse(localStorage.getItem('xm-glossary')||'{}');}catch(e){return{};}};
  const GLOSS_SYN={'みんな':['全体','各位','大家伙','大伙','诸位','所有人'],'皆':['全体','各位','诸位'],'先輩':['学长','学姐','前辈']};
  const applyGlossary=(t,orig)=>{let o=String(t||'');const g=glossary();Object.keys(g).forEach(k=>{if(!k||!g[k])return;if(orig&&!String(orig).includes(k))return;o=o.split(k).join(g[k]);(GLOSS_SYN[k]||[]).forEach(a=>{if(a!==g[k])o=o.split(a).join(g[k]);});});return o;};
  // v4.14整章上下文上送:术语表+作品/章节(站点+标题)+相邻页已译对话,给三载体context_memory
  const ctxPayload=(img)=>{try{const g=glossary();const series=(location.hostname||'site');const chapter=(document.title||location.pathname||'').slice(0,80);
    const imgs=[...document.images].filter(i=>i.naturalWidth>200);const idx=img?imgs.indexOf(img):-1;const adj=[];
    [idx-1,idx+1].forEach(j=>{const im=imgs[j];if(!im)return;const items=mangaCache[mangaCacheKey(im)]||[];
      items.slice(0,8).forEach(it=>{if(it.text)adj.push(it.text+' => '+(it.translation||''));});});
    const parts=[];if(Object.keys(g).length)parts.push('术语表:'+Object.entries(g).map(([a,b])=>a+'='+b).join('；'));
    if(adj.length)parts.push('相邻页对话:\n'+adj.join('\n'));
    return {series_id:series,chapter_id:chapter,page_index:idx>=0?idx:undefined,glossary:Object.keys(g).length?g:undefined,context:parts.join('\n').slice(0,3200)||undefined};}catch(e){return{};}};
  const mangaCacheKey=(img)=>{const u=img?(img.currentSrc||img.src||''):'manual';const g=glossary();let gh='';try{gh=JSON.stringify(g);}catch(e){}return [u,cfg.source,cfg.target,location.hostname,document.title||location.pathname,gh].join('|');};
  // Koharu思路精简:校对改译表(原文->人工修正译文),存localStorage,优先于机翻
  const proofMap=()=>{try{return JSON.parse(localStorage.getItem('xm-proof')||'{}');}catch(e){return{};}};
  const applyProof=(orig,t)=>{const m=proofMap();return (orig&&m[orig])?m[orig]:t;};
  // Koharu思路精简:竖排判定——高大于宽的气泡才竖排(竖排CJK),横框保持横排
  const wantVertical=(bw,bh)=>!!cfg.vertical&&bh>bw*1.15;
  // Koharu思路精简:校对点击绑定(点气泡改译文并记住,下次同原文自动用修正版)
  function proofBind(d){
    if(!cfg.proof)return;
    d.style.pointerEvents='auto';
    d.onclick=ev=>{ev.stopPropagation();
      const orig=d.dataset.xmOrig||d.title||'',cur=d.dataset.xmTrans||d.textContent;
      const v=prompt('校对改译（原文：'+orig+'）',cur);
      if(v===null||!v.trim())return;
      const m=proofMap();m[orig]=v.trim();
      try{localStorage.setItem('xm-proof',JSON.stringify(m));}catch(e){}
      d.dataset.xmTrans=v.trim();d.textContent=v.trim();
      showToast('已校对并记住，下次同原文自动用修正版');};
  }
  // Koharu思路精简:阅读顺序——漫画右到左、自上而下,按行带分组编号
  function readingOrder(els){
    const arr=els.map(e=>({e,l:parseFloat(e.style.left)||0,t:parseFloat(e.style.top)||0}));
    arr.sort((a,b)=>a.t-b.t||b.l-a.l);
    const rows=[];
    arr.forEach(x=>{const r=rows.find(r=>Math.abs(r.t-x.t)<8);if(r)r.items.push(x);else rows.push({t:x.t,items:[x]});});
    const out=[];rows.forEach(r=>{r.items.sort((a,b)=>b.l-a.l);r.items.forEach(x=>out.push(x.e));});
    return out;
  }
  // Libre融合:拟声词/脚本门控——纯重复假名/符号的拟声词不盖译文,保留原画
  const isSfx=t=>{const x=String(t||'').replace(/[\s、。,.!！?？…・~〜\-]/g,'');
    if(!x)return true;
    if(/^[\u30a1-\u30f6\u3041-\u3096]{1,5}$/.test(x)&&new Set(x).size<=2)return true; // 短重复假名拟声
    if(/^[!！?？…・~〜ー\-_=+*＊]+$/.test(x))return true;
    return false;};

  // Kites融合(GPL-3.0-or-later,署名见文件头):字色匹配/气泡扩容/Peek/注音过滤,自研实现
  const lum=(r,g,b)=>{const f=v=>{v/=255;return v<=0.03928?v/12.92:Math.pow((v+0.055)/1.055,2.4);};return 0.2126*f(r)+0.7152*f(g)+0.0722*f(b);};
  const pickFg=bg=>lum(bg[0],bg[1],bg[2])>0.35?'#111':'#fff'; // WCAG亮度选黑/白字
  const sampleCache=new WeakMap();
  function sampleBg(img,box){ // box为0-1000坐标;采样气泡四角内侧平均色,跨域污染返回null
    try{
      let cv=sampleCache.get(img);
      if(!cv){cv=document.createElement('canvas');const W=360;cv.width=W;cv.height=Math.max(1,Math.round(W*(img.naturalHeight||img.clientHeight||600)/(img.naturalWidth||img.clientWidth||360)));
        cv.getContext('2d').drawImage(img,0,0,cv.width,cv.height);sampleCache.set(img,cv);}
      const cx=cv.getContext('2d'),pts=[[0.12,0.15],[0.88,0.15],[0.12,0.85],[0.88,0.85]];
      let r=0,g=0,b=0,n=0;
      pts.forEach(pt=>{const x=Math.min(cv.width-1,Math.max(0,Math.round((box[0]+(box[2]-box[0])*pt[0])/1000*cv.width)));
        const y=Math.min(cv.height-1,Math.max(0,Math.round((box[1]+(box[3]-box[1])*pt[1])/1000*cv.height)));
        const d=cx.getImageData(x,y,1,1).data;r+=d[0];g+=d[1];b+=d[2];n++;});
      return n?[Math.round(r/n),Math.round(g/n),Math.round(b/n)]:null;
    }catch(e){return null;}
  }
  const isFurigana=(it,medH)=>{const t=String(it.text||'').trim();
    return !!cfg.furigana&&medH>0&&(it.box[3]-it.box[1])<medH*0.45&&/^[\u3041-\u3096\u30a1-\u30f6ー・]+$/.test(t)&&t.length<=8;};
  function peekBind(d){ // 长按隐藏译文看原图,松手恢复;校对/编辑开时不抢点击
    if(!cfg.peek||cfg.proof||cfg.bubbleEdit)return;
    d.style.pointerEvents='auto';let tm=null;
    const down=()=>{tm=setTimeout(()=>{d.style.opacity='0';},420);};
    const up=()=>{clearTimeout(tm);d.style.opacity='';};
    d.addEventListener('touchstart',down,{passive:true});d.addEventListener('touchend',up);d.addEventListener('touchcancel',up);
    d.addEventListener('mousedown',down);d.addEventListener('mouseup',up);d.addEventListener('mouseleave',up);
  }
  // Kites融合:整章ZIP导出(自研store-only ZIP+CRC32,不引外部库)
  const crcTable=(()=>{const t=[];for(let n=0;n<256;n++){let c=n;for(let k=0;k<8;k++)c=c&1?0xEDB88320^(c>>>1):c>>>1;t[n]=c>>>0;}return t;})();
  const crc32=buf=>{let c=0xFFFFFFFF;for(let i=0;i<buf.length;i++)c=crcTable[(c^buf[i])&255]^(c>>>8);return (c^0xFFFFFFFF)>>>0;};
  function zipStore(files){ // files:[{name,data:Uint8Array}]
    const enc=new TextEncoder(),chunks=[],central=[];let off=0;
    const u16=v=>[v&255,(v>>8)&255],u32=v=>[v&255,(v>>8)&255,(v>>16)&255,(v>>24)&255];
    files.forEach(f=>{const name=enc.encode(f.name),crc=crc32(f.data);
      const head=new Uint8Array([].concat(u32(0x04034b50),u16(20),u16(0x800),u16(0),u16(0),u16(0),u32(crc),u32(f.data.length),u32(f.data.length),u16(name.length),u16(0)));
      chunks.push(head,name,f.data);
      central.push(new Uint8Array([].concat(u32(0x02014b50),u16(20),u16(20),u16(0x800),u16(0),u16(0),u16(0),u32(crc),u32(f.data.length),u32(f.data.length),u16(name.length),u16(0),u16(0),u16(0),u16(0),u32(0),u32(off))),name);
      off+=head.length+name.length+f.data.length;});
    const cenSize=central.reduce((a,c)=>a+c.length,0);
    const end=new Uint8Array([].concat(u32(0x06054b50),u16(0),u16(0),u16(files.length),u16(files.length),u32(cenSize),u32(off),u16(0)));
    return new Blob(chunks.concat(central,[end]),{type:'application/zip'});
  }
  function overlayBubbles(img,items,prov,yRange){
    const wrap=ensureWrap(img);
    if(!prov)wrap.querySelectorAll('.xm-prov').forEach(e=>{const y=parseFloat(e.style.top);if(!yRange||(y>=yRange[0]*100-2&&y<=yRange[1]*100+2))e.remove();});
    else if(wrap.querySelector('.xm-final'))return; // 已有精修层不盖临时层
    const placed=[];
    wrap.querySelectorAll('.xm-bubble').forEach(e=>{const l=parseFloat(e.style.left)||0,t=parseFloat(e.style.top)||0,w=parseFloat(e.style.width)||0,h=parseFloat(e.style.height)||0;placed.push({left:l,top:t,right:l+w,bottom:t+h});});
    const heights=items.map(x=>x.box[3]-x.box[1]).sort((a,b)=>a-b);const medH=heights.length?heights[Math.floor(heights.length/2)]:0; // Kites注音过滤基准
    dedupeItems(items).forEach(it=>{
      if(cfg.sfxGate&&isSfx(it.text))return; // Libre拟声词门控:不译拟声词
      if(!prov&&isFurigana(it,medH))return; // Kites注音过滤:小字假名注音不成气泡
      it=Object.assign({},it,{translation:applyProof(it.text,applyGlossary(it.translation))}); // 系列术语表+校对修正优先
      const b=it.box,d=document.createElement('div');
      d.className='xm-bubble '+(prov?'xm-prov':'xm-final');d.textContent=it.translation;d.title=it.text;d.dataset.xmOrig=it.text||'';d.dataset.xmTrans=it.translation||''; // Koharu校对:存原文/译文
      if(cfg.bubbleEdit){d.style.pointerEvents='auto';d.onclick=ev=>{ev.stopPropagation();d.remove();showToast('已删该气泡（气泡编辑）');};}
      // 贴合原气泡:宽高不超过原框(上限46%宽/30%高),字号按框宽与字数自动缩,溢出裁剪不挡图
      let bw=Math.min((b[2]-b[0])/10,46),bh=Math.min((b[3]-b[1])/10,30);
      let bLeft=b[0]/10,bTop=b[1]/10;
      if(cfg.bubbleFit&&!prov&&it.translation.length>Math.max(8,bw*0.9)){const nbw=Math.min(46,bw*1.4),nbh=Math.min(30,bh*1.2);bLeft=Math.max(0,Math.min(100-nbw,bLeft-(nbw-bw)/2));bTop=Math.max(0,Math.min(100-nbh,bTop-(nbh-bh)/2));bw=nbw;bh=nbh;} // Kites气泡扩容贴合
      let rect={left:bLeft,top:bTop,right:bLeft+bw,bottom:bTop+bh};
      if(placed.some(q=>rectsOverlap(rect,q))){ // 碰撞轻微下移避让,仍重叠跳过不叠字
        const sh={left:bLeft,top:Math.min(98-bh,bTop+2.2),right:bLeft+bw,bottom:Math.min(98,bTop+2.2+bh)};
        if(!placed.some(q=>rectsOverlap(sh,q))){rect=sh;bTop=sh.top;}else return;}
      placed.push(rect);
      const iw=img.clientWidth||innerWidth;
      const boxPx=bw/100*iw,perLine=Math.max(4,Math.floor(boxPx/13));
      const lines=Math.max(1,Math.ceil(it.translation.length/perLine));
      const fs=Math.max(9,Math.min(15,Math.floor(boxPx/Math.max(6,Math.min(it.translation.length,perLine))*1.55),Math.floor((bh/100*(img.clientHeight||600))/lines*0.82)||15));
      // M3MONs排版思路(MIT):嵌字样式=透明底+黑字白描边贴进原气泡;默认关,原玻璃气泡保留
      const typeset=cfg.typeset&&!prov;
      const bgC=(cfg.colorMatch&&!prov)?sampleBg(img,b):null;const fgC=bgC?pickFg(bgC):'#111'; // Kites字色匹配
      d.style.cssText=`position:absolute;left:${bLeft}%;top:${bTop}%;width:${bw}%;max-width:46%;height:${bh}%;max-height:30%;display:flex;align-items:center;justify-content:center;text-align:center;overflow:hidden;word-break:break-all;${typeset?'background:transparent;border:none;box-shadow:none;text-shadow:0 0 3px #fff,0 0 3px #fff,0 0 5px #fff,1px 1px 0 #fff,-1px -1px 0 #fff;':(bgC?('background:rgba('+bgC[0]+','+bgC[1]+','+bgC[2]+',.94);border:none;box-shadow:0 2px 8px rgba(0,0,0,.12);'):(cfg.eraseFill&&!prov?'background:#fff;border:none;box-shadow:none;':'background:rgba(255,255,255,'+(prov?'.78':'.88')+');-webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px);border:1px '+(prov?'dashed':'solid')+' rgba(255,126,182,.5);box-shadow:0 2px 8px rgba(0,0,0,.12);'))}color:${fgC};font-size:${fs}px;font-weight:700;line-height:1.25;padding:2px 4px;border-radius:10px;z-index:9999;box-sizing:border-box;pointer-events:none;touch-action:pan-y pan-x`;
      if(cfg.bubbleEdit)d.style.pointerEvents='auto'; // 气泡编辑:cssText后恢复可点
      if(wantVertical(bw,bh)&&!prov){d.style.writingMode='vertical-rl';d.style.textOrientation='upright';} // Koharu竖排CJK精简
      proofBind(d); // Koharu校对改译精简(开时覆盖点击,关时不影响气泡编辑)
      peekBind(d); // Kites长按看原图
      if(showingOriginal)d.style.display='none';
      wrap.appendChild(d);
    });
  }
  // 缩图压缩720宽灰度q68(实测185KB→85KB)+长图切块(可见块优先,块间并行,增量上屏)
  async function imgTiles(img){
    const src=img.currentSrc||img.src;
    if(await isTransparentImg(img)){const e=new Error('transparent placeholder filtered');e.xmFiltered=true;throw e;}
    let blob=null,lastErr=null;
    for(let attempt=0;attempt<3&&!blob;attempt++){ // 有限重试:网络类退避重试,跨域/防盗链不硬重试
      try{
        const resp=await fetch(src,{credentials:'omit',referrerPolicy:'no-referrer'});
        if(!resp.ok)throw new Error('HTTP '+resp.status+(resp.status===403?' forbidden hotlink':''));
        blob=await resp.blob();
        if(!/^image\//.test(blob.type||'')&&blob.size<2048)throw new Error('not image resource');
      }catch(e){
        lastErr=e;const c=classifyLoadError(e,src);
        if(typeof mangaLog==='function')mangaLog(img,'image-load',c.kind,c.label+' attempt '+(attempt+1));
        if(!c.retry||attempt===2)break;
        await new Promise(r=>setTimeout(r,600*(attempt+1)+Math.random()*400));
      }
    }
    if(!blob){const c=classifyLoadError(lastErr,src);const e=new Error(c.label+'（'+c.kind+'）');e.xmLoadKind=c.kind;throw e;}
    const bmp=await createImageBitmap(blob);
    const W=Math.min(720,bmp.width),scale=W/bmp.width,H=Math.round(bmp.height*scale);
    const tileH=Math.round(W*1.6),n=H>tileH*1.25?Math.ceil(H/tileH):1,tiles=[];
    const r=img.getBoundingClientRect();
    const visY=r.height?Math.min(1,Math.max(0,-r.top/r.height)):0;
    for(let i=0;i<n;i++){
      const y0=Math.max(0,i*tileH-Math.round(tileH*.06)),y1=Math.min(H,(i+1)*tileH+Math.round(tileH*.06));
      const tc=document.createElement('canvas');tc.width=W;tc.height=y1-y0; // 只建单块画布,长图不建整图大画布(iOS上限/内存)
      const cx=tc.getContext('2d');
      cx.drawImage(bmp,0,y0/scale,bmp.width,(y1-y0)/scale,0,0,W,y1-y0);
      try{ // 预处理只做单块并让出主线程,避免长图逐像素卡死页面
        const id=cx.getImageData(0,0,W,y1-y0),d=id.data;
        let sum=0,mn=255,mx=0;
        for(let k=0;k<d.length;k+=4){const g=d[k]*0.299+d[k+1]*0.587+d[k+2]*0.114;d[k]=d[k+1]=d[k+2]=g;sum+=g;if(g<mn)mn=g;if(g>mx)mx=g;}
        const avg=sum/(d.length/4),invert=avg<110,span=Math.max(1,mx-mn);
        for(let k=0;k<d.length;k+=4){let g=(d[k]-mn)*255/span;if(invert)g=255-g;d[k]=d[k+1]=d[k+2]=g;}
        // 锐化(zimg/libplacebo图像处理思路自研):3x3拉普拉斯轻锐化,文字边缘更清;跳过边缘像素
        const src2=new Uint8ClampedArray(d),W2=W,H2=y1-y0;
        for(let y=1;y<H2-1;y++)for(let x=1;x<W2-1;x++){const k=(y*W2+x)*4;
          const g=src2[k]*1.6-(src2[k-4]+src2[k+4]+src2[k-W2*4]+src2[k+W2*4])*0.15;
          d[k]=d[k+1]=d[k+2]=g<0?0:g>255?255:g;}
        cx.putImageData(id,0,0);
      }catch(e){}
      tiles.push({b64:tc.toDataURL('image/jpeg',0.65).split(',')[1],cv:tc,y0:y0/H,y1:y1/H,
        pri:Math.abs((y0+y1)/2/H-visY)});
      await new Promise(res=>setTimeout(res,0)); // 让出主线程,滑动不卡
    }
    try{bmp.close&&bmp.close();}catch(e){}
    tiles.sort((a,b)=>a.pri-b.pri);
    return tiles;
  }
  // 客户端OCR快速层(Tesseract.js懒加载,仅当前/下一屏;站点CSP拦则自动只用视觉)
  // 语言包按需下载(mobile版):日韩英核心,其余按需;下载缓存到IndexedDB,OCR走同源CDN语言路径
  const OCR_LANG_MAP={ja:'jpn',en:'eng',ko:'kor',fr:'fra',de:'deu',es:'spa',ru:'rus','zh-CN':'chi_sim','zh-TW':'chi_tra'};
  const PACK_DB='xm_lang_packs_v1';
  function openPackDB(){return new Promise((res,rej)=>{const r=indexedDB.open(PACK_DB,1);
    r.onupgradeneeded=()=>r.result.createObjectStore('packs');r.onsuccess=()=>res(r.result);r.onerror=()=>rej(r.error);});}
  async function getPack(code){try{const db=await openPackDB();return await new Promise((res,rej)=>{
    const r=db.transaction('packs','readonly').objectStore('packs').get(code);
    r.onsuccess=()=>res(r.result||null);r.onerror=()=>rej(r.error);});}catch(e){return null;}}
  async function savePack(code,blob){const db=await openPackDB();return new Promise((res,rej)=>{
    const tx=db.transaction('packs','readwrite');tx.objectStore('packs').put(blob,code);
    tx.oncomplete=()=>res();tx.onerror=()=>rej(tx.error);});}
  async function listPacks(){try{const db=await openPackDB();return await new Promise((res,rej)=>{
    const r=db.transaction('packs','readonly').objectStore('packs').getAllKeys();
    r.onsuccess=()=>res(r.result||[]);r.onerror=()=>rej(r.error);});}catch(e){return [];}}
  async function deletePack(code){const db=await openPackDB();return new Promise((res,rej)=>{
    const tx=db.transaction('packs','readwrite');tx.objectStore('packs').delete(code);
    tx.oncomplete=()=>res();tx.onerror=()=>rej(tx.error);});}
  async function ensureLangPack(lang){const code=OCR_LANG_MAP[lang];if(!code)throw new Error('暂不支持该语言包');
    let blob=await getPack(code);
    if(!blob){const url='https://cdn.jsdelivr.net/npm/@tesseract.js-data/'+code+'@1.0.0/4.0.0_best_int/'+code+'.traineddata.gz';
      const res=await fetch(url);if(!res.ok)throw new Error('下载失败 HTTP '+res.status);
      blob=await res.blob();await savePack(code,blob);}
    return blob;}
  let ocrWorkerP=null;let ocrLang='';
  function ocrWorker(){
    const want=OCR_LANG_MAP[cfg.source]||'eng';
    if(ocrWorkerP&&ocrLang&&ocrLang!==want){const old=ocrWorkerP;ocrWorkerP=null;old.then(w=>w.terminate&&w.terminate()).catch(()=>{});}
    if(ocrWorkerP)return ocrWorkerP;
    ocrWorkerP=(async()=>{
      await new Promise((res,rej)=>{const sc=document.createElement('script');
        sc.src='https://cdn.jsdelivr.net/npm/tesseract.js@5/dist/tesseract.min.js';
        sc.onload=res;sc.onerror=rej;document.head.appendChild(sc);});
      const lang=OCR_LANG_MAP[cfg.source]||'eng';ocrLang=lang;
      return Tesseract.createWorker(lang,1,{langPath:'https://cdn.jsdelivr.net/npm/@tesseract.js-data/'+lang+'@1.0.0/4.0.0_best_int',gzip:true});
    })().catch(e=>{ocrWorkerP=null;throw e;});
    return ocrWorkerP;
  }
  let ocrChain=Promise.resolve();
  async function clientOCR(img,tile){
    const run=async()=>{
    const w=await ocrWorker();
    const {data}=await w.recognize(tile.cv);
    const lines=[];
    (data.blocks||[]).forEach(b=>(b.paragraphs||[]).forEach(pg=>(pg.lines||[]).forEach(l=>{
      const t=(l.text||'').trim();
      if(t.length>=3&&l.confidence>=80&&!garbled(t)&&/[A-Za-z\u3040-\u30ff\uac00-\ud7af]{3,}/.test(t))
        lines.push({text:t,box:[l.bbox.x0/tile.cv.width*1000,
          (tile.y0+(l.bbox.y0/tile.cv.height)*(tile.y1-tile.y0))*1000,
          l.bbox.x1/tile.cv.width*1000,
          (tile.y0+(l.bbox.y1/tile.cv.height)*(tile.y1-tile.y0))*1000]});
    })));
    if(!lines.length)return;
    const out=await translateTexts(lines.map(l=>l.text));
    const provItems=lines.map((l,i)=>({text:l.text,translation:out[i],box:l.box})).filter(saneItem);
    if(provItems.length)overlayBubbles(img,provItems,true,[tile.y0,tile.y1]);
    };
    ocrChain=ocrChain.then(run,run); return ocrChain; // 单worker串行识别,多图并发不再互抢卡死
  }
  // 优先级队列:当前屏>下方近屏(阅读方向)>上方>远处;滚动时重排待译
  const mangaQ=[];const retryTimers=new WeakSet();let mangaRunning=0;const MANGA_MAXC=2;const mangaRetry=new WeakMap();let epFlip=0,chapterTotal=0,chapterDone=0;const mangaWaiting=new Set();let visionLast=0; // 并发2防烧免费视觉限速(实测4图x2块=8并发大面积503)
  function imgPri(img){
    const r=img.getBoundingClientRect(),vh=innerHeight;
    if(r.bottom>0&&r.top<vh)return Math.abs(r.top+r.height/2-vh/2)/vh;      // 当前屏最优先
    if(r.top>=vh)return 2+(r.top-vh)/vh;                                      // 下方按距离
    return 50+Math.abs(r.bottom)/vh;                                          // 已滑过最后补
  }
  function pumpManga(){
    mangaQ.sort((a,b)=>imgPri(a)-imgPri(b));
    while(mangaRunning<MANGA_MAXC&&mangaQ.length){
      const img=mangaQ.shift();
      if(img.__xmTask&&img.__xmTask.cancelled){queuedImgs.delete(img);continue;}
      mangaRunning++;if(img.__xmTask)img.__xmTask.state='ocr';
      runManga(img).catch(e=>{mangaLog(img,'uncaught','error',e&&e.message||e);setStage(img,'failed',e&&e.message);scheduleMangaRetry(img,e&&e.retryAfter);})
        .finally(()=>{mangaRunning--;chapterDone++;queuedImgs.delete(img);
          if(img.__xmTask&&!img.__xmTask.cancelled)img.__xmTask.state=doneImgs.has(img)?'done':'waiting';
          updateBadge();pumpManga();});
    }
    updateBadge();
  }
  function updateBadge(){
    const b=document.getElementById('xm-badge');if(!b)return;
    const left=mangaQ.length+mangaRunning+mangaWaiting.size; // 退避等待中的也算未完成,徽标不假消失
    b.textContent=left?String(left):'';b.style.display=left?'flex':'none';
  }
  let scrollT=null;
  addEventListener('scroll',()=>{if(scrollT)return;
    scrollT=setTimeout(()=>{scrollT=null;if(mangaMode)pumpManga();if(cfg.auto||hasTranslated)translateFeed(document.body);},400);},{passive:true}); // 滚动续译懒加载文本+漫画重排
  function scheduleMangaRetry(img,retryAfterSec){
    const n=(mangaRetry.get(img)||0)+1;mangaRetry.set(img,n);
    if(n>8){setStage(img,'failed','重试已达上限，点漫画翻译可手动再试');return;}
    const base=retryAfterSec?Math.min(900,Math.max(5,retryAfterSec))*1000:Math.min(60000,15000*n);
    const delay=base+Math.random()*5000; // 服务器Retry-After优先,否则15/30/45/60s退避+抖动
    setStage(img,'waiting','约'+Math.round(delay/1000)+'秒后自动重试');
    if(retryTimers.has(img))return;retryTimers.add(img);mangaWaiting.add(img);updateBadge();
    if(n===1)showToast('漫画视觉限速中，约'+Math.round(delay/1000)+'秒后自动重试，不用手动点');
    setTimeout(()=>{mangaWaiting.delete(img);retryTimers.delete(img);queuedImgs.delete(img);updateBadge();
      if(mangaMode&&img.isConnected)translateImg(img);},delay);
  }
  const mangaDiag=[];
  // 长图分块断点续跑：成功块和明确无文字块持久化，失败块下次只补跑自身。
  const TILE_STATE_KEY='xm-manga-tile-state-v1';
  const tileStateStore=()=>safeStore(TILE_STATE_KEY,{});
  const tileStateSave=(store)=>{try{const keys=Object.keys(store);if(keys.length>80)keys.slice(0,keys.length-80).forEach(k=>delete store[k]);localStorage.setItem(TILE_STATE_KEY,JSON.stringify(store));}catch(e){}};
  const hashKey=(v)=>{let h=2166136261;for(let i=0;i<v.length;i++){h^=v.charCodeAt(i);h=Math.imul(h,16777619);}return (h>>>0).toString(36);};
  function mangaLog(img,stage,status,detail){
    const item={at:new Date().toISOString(),url:(img&&(img.currentSrc||img.src)||'').slice(0,220),stage,status,detail:String(detail||'').slice(0,220)};
    mangaDiag.push(item);if(mangaDiag.length>80)mangaDiag.shift();
    try{localStorage.setItem('xm-manga-diag',JSON.stringify(mangaDiag.slice(-50)));}catch(e){}
  }
  function validMangaItems(items){return Array.isArray(items)&&items.every(it=>it&&typeof it.text==='string'&&Array.isArray(it.box)&&it.box.length===4&&it.box.every(Number.isFinite));}
  async function runManga(img){
    const taskVersion=mangaConfigVersion, taskSource=cfg.source, taskTarget=cfg.target;
    const src=img.currentSrc||img.src,key=mangaCacheKey(img);
    if(mangaCache[key]){overlayBubbles(img,mangaCache[key]);doneImgs.add(img);imgDoneSrc.set(img,src);mangaLog(img,'cache','hit',mangaCache[key].length+' items');return;}
    mangaLog(img,'start','running','manga task started');setStage(img,'loading');
    let tiles;
    try{tiles=await imgTiles(img);mangaLog(img,'image','ok',tiles.length+' tile(s)');setStage(img,'ocr',tiles.length+'块');}
    catch(e){
      if(e&&e.xmFiltered){setStage(img,'filtered','透明占位图');doneImgs.add(img);return;}
      mangaLog(img,'image','fallback',e&&e.message||e);setStage(img,'loading','直连失败，服务器代取');
      try{
        const r=await api('/manga',Object.assign({image_url:src,source:taskSource,target:taskTarget},ctxPayload(img)),0,60000,Math.max(2,ENDPOINTS.length));
        const j=await r.json();
        if(!j.ok||!validMangaItems(j.items))throw new Error(j.error||'服务端返回结构无效');
        if(j.items.length){mangaCache[key]=dedupeItems(j.items);saveMangaCache();overlayBubbles(img,mangaCache[key]);doneImgs.add(img);imgDoneSrc.set(img,src);mangaRetry.delete(img);hasTranslated=true;mangaLog(img,'complete','ok','image-url '+j.items.length+' items');return;}
        if(j.no_text===true){doneImgs.add(img);imgDoneSrc.set(img,src);mangaRetry.delete(img);mangaLog(img,'complete','no-text','server confirmed no readable text · '+(j.method||'vision')+(j.fallback_reason?' · '+j.fallback_reason:''));return;}
        mangaLog(img,'ocr','empty-uncertain','empty response without no_text confirmation');scheduleMangaRetry(img);return;
      }catch(e2){mangaLog(img,'server','error',e2&&e2.message||e2);setStage(img,e2&&e2.visionUnavailable?'waiting':'failed',e2&&e2.message);scheduleMangaRetry(img,e2&&e2.retryAfter);return;}
    }
    const stateStore=tileStateStore(),stateId=hashKey(key),saved=stateStore[stateId]&&stateStore[stateId].src===src?stateStore[stateId].tiles||{}:{};
    const all=[],seen=new Set();let ti=0,failed=0,empty=0,remaining=0,maxRetryAfter=0;
    const tileId=t=>Math.round(t.y0*100000)+'-'+Math.round(t.y1*100000);
    const addItems=items=>{for(const it of items||[]){const k=it.text+'@'+Math.round(it.box[1]/30);if(!seen.has(k)){seen.add(k);all.push(it);}}};
    // 恢复此前成功块的结果；明确 no_text 的块也算已完成，不会无限重试空白页。
    for(const tile of tiles){const st=saved[tileId(tile)];if(st&&st.status==='ok'&&Array.isArray(st.items))addItems(st.items);else if(st&&st.status==='no_text')empty++;}
    const pending=tiles.filter(t=>{const st=saved[tileId(t)];return !(st&&(st.status==='ok'||st.status==='no_text'));});
    remaining=pending.length;
    if(all.length)overlayBubbles(img,all,false); // 页面刷新后恢复已成功切块的译文覆盖层
    async function tileWorker(){
      while(ti<pending.length){
        const tile=pending[ti++],id=tileId(tile),tileNo=tiles.indexOf(tile)+1;
        if(img.isConnected&&imgPri(img)<4&&cfg.clientOcr)clientOCR(img,tile).catch(e=>mangaLog(img,'client-ocr','error',e&&e.message||e));
        try{
          const waitMs=Math.max(0,1400-(Date.now()-visionLast));if(waitMs)await new Promise(r=>setTimeout(r,waitMs));visionLast=Date.now();
          const r=await api('/manga',Object.assign({image_b64:tile.b64,source:taskSource,target:taskTarget},ctxPayload(img)),0,60000,Math.max(2,ENDPOINTS.length),null,epFlip++%ENDPOINTS.length);
          const j=await r.json();
          if(!j.ok||!validMangaItems(j.items))throw new Error(j.error||'OCR返回数据结构无效');
          if(!j.items.length){
            if(j.no_text===true){saved[id]={status:'no_text',at:Date.now()};empty++;mangaLog(img,'ocr','no-text','tile '+tileNo+'/'+tiles.length+' · '+(j.method||'vision')+(j.fallback_reason?' · '+j.fallback_reason:''));}
            else{failed++;mangaLog(img,'ocr','empty-uncertain','tile '+tileNo+'/'+tiles.length+'; retry required · '+(j.method||'unknown')+(j.fallback_reason?' · '+j.fallback_reason:''));}
            stateStore[stateId]={src,tiles:saved,updated_at:Date.now()};tileStateSave(stateStore);
            continue;
          }
          const mapped=j.items.map(it=>({text:it.text,translation:it.translation||'',box:[it.box[0],(tile.y0+it.box[1]/1000*(tile.y1-tile.y0))*1000,it.box[2],(tile.y0+it.box[3]/1000*(tile.y1-tile.y0))*1000]}))
            .filter(it=>it.box.every(Number.isFinite)&&it.box[2]>it.box[0]&&it.box[3]>it.box[1]);
          if(!mapped.length)throw new Error('OCR结果坐标无效或无可用译文');
          addItems(mapped);saved[id]={status:'ok',items:mapped.slice(0,100),at:Date.now()};
          mangaLog(img,'ocr','ok','tile '+tileNo+'/'+tiles.length+': '+mapped.length+' items · '+(j.method||'unknown')+(j.fallback_reason?' · '+j.fallback_reason:''));
          overlayBubbles(img,mapped,false,[tile.y0,tile.y1]);
        }catch(e){failed++;if(e&&e.retryAfter)maxRetryAfter=Math.max(maxRetryAfter,e.retryAfter);setStage(img,e&&e.visionUnavailable?'waiting':'failed','tile '+tileNo+' '+(e&&e.message||e));mangaLog(img,'tile-'+tileNo,'error',e&&e.message||e);}
        stateStore[stateId]={src,tiles:saved,updated_at:Date.now()};tileStateSave(stateStore);
      }
    }
    await tileWorker();
    if(taskVersion!==mangaConfigVersion){mangaLog(img,'complete','stale','language/settings changed during request; result discarded');return;}
    stateStore[stateId]={src,tiles:saved,updated_at:Date.now()};tileStateSave(stateStore);
    if(failed===0&&all.length&&empty+Object.keys(saved).filter(k=>saved[k]&&saved[k].status==='ok').length===tiles.length){
      mangaCache[key]=dedupeItems(all);saveMangaCache();doneImgs.add(img);imgDoneSrc.set(img,src);mangaRetry.delete(img);hasTranslated=true;
      delete stateStore[stateId];tileStateSave(stateStore);setStage(img,'typeset');mangaLog(img,'complete','ok',all.length+' items; '+empty+' confirmed empty tiles');setStage(img,'done',all.length+'条');if(window.__xmBig)window.__xmBig();
    }else if(failed>0){mangaLog(img,'complete','partial',all.length+' items restored; '+failed+' failed/uncertain tiles will retry only');scheduleMangaRetry(img,maxRetryAfter||undefined);}
    else if(all.length===0&&empty===tiles.length){doneImgs.add(img);imgDoneSrc.set(img,src);mangaRetry.delete(img);delete stateStore[stateId];tileStateSave(stateStore);mangaLog(img,'complete','no-text','all '+tiles.length+' tiles explicitly confirmed empty');setStage(img,'done','无文字');}
    else{mangaLog(img,'complete','error','incomplete tile state; '+remaining+' pending');scheduleMangaRetry(img);}
  }
  function translateImg(img){
    const current=img.currentSrc||img.src||'';const previous=imgDoneSrc.get(img);
    if(!current||isJunkImg(img)){if(img)setStage(img,'filtered','非漫画资源');return;}
    if(previous&&previous!==current){doneImgs.delete(img);queuedImgs.delete(img);mangaRetry.delete(img);}
    if(doneImgs.has(img)||queuedImgs.has(img))return;
    const urlKey=current+'|'+cfg.source+'>'+cfg.target;
    const existing=mangaTasks.get(urlKey);
    if(existing&&existing.state!=='done'&&existing.state!=='failed'&&existing.state!=='cancelled'){
      mangaLog(img,'dedupe','hit','同URL任务已在'+(XM_STAGE[existing.state]||existing.state)+'，不重复触发');return;
    }
    const task={url:current,state:'queued',at:Date.now(),cancelled:false,img};
    mangaTasks.set(urlKey,task);img.__xmTask=task;
    setStage(img,'queued');
    queuedImgs.add(img);imgDoneSrc.set(img,current);mangaQ.push(img);pumpManga();
  }
  function cancelMangaTask(img){
    const t=img&&img.__xmTask;if(!t)return false;
    t.cancelled=true;t.state='cancelled';setStage(img,'cancelled');
    const qi=mangaQ.indexOf(img);if(qi>=0)mangaQ.splice(qi,1);
    queuedImgs.delete(img);updateBadge();return true;
  }
  window.__xmCancelManga=cancelMangaTask;
  // 提前读取整页所有漫画图链接(含懒加载data-src/srcset)批量预译
  function imgURL(im){
    const ds=im.dataset||{};
    let u=im.currentSrc||im.src||ds.src||ds.original||ds.lazySrc||ds.url||'';
    if((!u||/placeholder|blank|loading|1x1/i.test(u))&&im.srcset){
      const parts=im.srcset.split(',').map(s=>s.trim().split(/\s+/));
      u=(parts[parts.length-1]||[])[0]||u;
    }
    return u;
  }
  function collectChapter(){
    const imgs=[...document.querySelectorAll('img')].filter(im=>{
      const u=imgURL(im);if(!u||u.startsWith('data:'))return false;
      return isReadingImg(im); // 封面/缩略图不译,只译阅读页大图
    });
    let added=0;collectChapter._n=0;const seenUrls=new Set();
    imgs.forEach(im=>{
      const uu=imgURL(im);if(seenUrls.has(uu))return;seenUrls.add(uu); // 同URL多IMG只译一份
      const u=imgURL(im);
      if((!im.src||/placeholder|blank|loading/i.test(im.src))&&u!==im.src)im.src=u; // 懒加载图提前真加载
      else if(!im.complete&&collectChapter._n<6){collectChapter._n++;const pre=new Image();pre.src=u;} // 限前6张预热省流量(mobile版)
      if(!doneImgs.has(im)&&!queuedImgs.has(im))added++;
      translateImg(im);
    });
    imgs.forEach(im=>{if(!doneImgs.has(im))mangaRetry.delete(im);}); // 手动点=重置退避,卡住的重新排
    chapterTotal=imgs.length;
    return {total:imgs.length,added};
  }
  const io=new IntersectionObserver(es=>{
    es.forEach(e=>{if(e.isIntersecting&&enabled()&&(mangaMode||cfg.auto))translateImg(e.target);});
  },{rootMargin:'300% 0px'});
  function watchImgs(root){
    (root||document).querySelectorAll('img').forEach(im=>{
      const big=()=>isReadingImg(im);
      if(big())io.observe(im);
      if(!im.dataset.xmWatch){im.dataset.xmWatch='1';im.addEventListener('load',()=>{if(big())io.observe(im);if(mangaMode&&big())translateImg(im);});}
    });
  }
  // 刷到新内容：监听DOM增量，新图/新帖自动入队翻译，不中断已有队列
  const mo = new MutationObserver(muts => {
    for (const m of muts) for (const n of m.addedNodes) {
      if (n.nodeType !== 1) continue;
      scheduleAds();killMetaRefresh();
      if (!enabled() || !(cfg.auto||mangaMode||hasTranslated)) continue; // 已开始翻译后新内容自动续译
      if (n.tagName === 'IMG') watchImgs(n.parentElement || document);
      else if (n.querySelectorAll) { watchImgs(n); if(cfg.auto||hasTranslated)translateFeed(document.body); }
    }
  });
  // 信息流文本增量翻译（刷到即译，已译缓存不重复）
  let seenText=new WeakSet();const origMap=new WeakMap();const transMap=new WeakMap();const doneNodes=[];
  // 段落双语块(借鉴思路自研):原文不动,译文成块插在段落后,四种主题;同段多文本节点合并一块
  const dualMap=new WeakMap();
  function blockOf(node){const par=node.parentElement;if(!par)return null;
    const b=par.closest('p,li,h1,h2,h3,h4,h5,h6,td,th,blockquote,figcaption,dt,dd,summary')||par;
    if(!b||/^(BODY|HTML)$/.test(b.tagName)||b.closest('#xm-menu,#xm-toast,#xm-fab'))return null;return b;}
  function insertDual(node,translation){
    const block=blockOf(node);if(!block||!block.parentNode)return false;
    let rec=dualMap.get(block);
    if(!rec||!rec.el.isConnected){
      const el=document.createElement('div');el.className='xm-dual xm-dual-'+cfg.dualTheme;
      block.after(el);rec={el,parts:new Map()};dualMap.set(block,rec);}
    rec.parts.set(node,translation);
    rec.el.className='xm-dual xm-dual-'+cfg.dualTheme;
    rec.el.textContent=[...rec.parts.values()].join(' ');
    rec.el.style.display=showingOriginal?'none':'';
    return true;}
  function removeDuals(){document.querySelectorAll('.xm-dual').forEach(e=>e.remove());}
  const textAttempts=new WeakMap();let feedRunning=false,feedPending=false,feedRetryT=null;
  async function translateFeed(root){
    if(!enabled()||cfg.scope==='selection')return 0;
    if(feedRunning){feedPending=true;return 0;} // 并发调用合并,跑完自动再扫一轮
    feedRunning=true;
    let total=0;
    try{
      for(let round=0;round<40;round++){ // 循环译完整页:旧版只译首批60处就停(嘉嘉反馈根因)
        const walker=document.createTreeWalker(root||document.body,NodeFilter.SHOW_TEXT,{acceptNode(n){
          const t=n.nodeValue.trim();if(t.length<2||seenText.has(n))return NodeFilter.FILTER_REJECT;
          const par=n.parentElement;if(!par||/SCRIPT|STYLE|NOSCRIPT|TEXTAREA/.test(par.tagName))return NodeFilter.FILTER_REJECT;
          if(par.closest('#xm-menu,#xm-toast,#xm-fab,.xm-bubble,.xm-dual'))return NodeFilter.FILTER_REJECT;
          if(cfg.scope==='title'&&!par.closest('h1,h2,h3,h4,h5,h6'))return NodeFilter.FILTER_REJECT;
          if(!/[A-Za-z\u3040-\u30ff\uac00-\ud7af]{2,}/.test(t))return NodeFilter.FILTER_REJECT;
          if(cfg.target.startsWith('zh')&&/[\u4e00-\u9fff]/.test(t)&&!/[A-Za-z\u3040-\u30ff\uac00-\ud7af]{4,}/.test(t))return NodeFilter.FILTER_REJECT;
          return NodeFilter.FILTER_ACCEPT;}});
        const nodes=[];let n;while((n=walker.nextNode())&&nodes.length<300)nodes.push(n);
        if(!nodes.length)break;
        nodes.sort((a,b)=>Math.abs(a.parentElement.getBoundingClientRect().top-innerHeight/2)-Math.abs(b.parentElement.getBoundingClientRect().top-innerHeight/2));
        const batch=nodes.slice(0,60);
        let out;
        try{out=await translateTexts(batch.map(x=>x.nodeValue.trim()));}
        catch(e){out=batch.map(()=>null);}
        let cnt=0,failed=0;
        batch.forEach((x,i)=>{
          if(out[i]&&out[i]!==x.nodeValue.trim()){
            seenText.add(x);origMap.set(x,x.nodeValue);transMap.set(x,out[i]);doneNodes.push(x);
            if(cfg.bilingual&&insertDual(x,out[i])){}
            else if(!showingOriginal)x.nodeValue=out[i];
            cnt++;
          }else{ // 失败/未变:记次数,3次后才放弃,期间留待重试不永久跳过
            const a=(textAttempts.get(x)||0)+1;textAttempts.set(x,a);
            if(a>=3)seenText.add(x);else failed++;
          }});
        total+=cnt;
        if(cnt){hasTranslated=true;if(window.__xmBig)window.__xmBig();}
        if(failed&&!cnt){ // 整批失败多半限速:停本轮防锤,8秒后自动续译
          clearTimeout(feedRetryT);
          feedRetryT=setTimeout(()=>{if(enabled()&&(cfg.auto||hasTranslated||mangaMode))translateFeed(document.body);},8000);
          break;
        }
        if(nodes.length<=60&&!failed)break;
        await new Promise(r2=>setTimeout(r2,30)); // 批间让出,不卡滑动
      }
    }finally{
      feedRunning=false;
      if(feedPending){feedPending=false;setTimeout(()=>translateFeed(document.body),50);}
    }
    return total;
  }
  // 广告拦截(可开关,默认开):隐藏广告位/弹窗浮层/推广条;只藏不删,关开关即恢复;避开正文与自家界面
  const AD_SEL=[
   'ins.adsbygoogle','[data-ad-slot]','[data-ad-client]','[data-ad]','[id^="google_ads"]','[id*="div-gpt-ad"]',
   'iframe[src*="doubleclick"]','iframe[src*="googlesyndication"]','iframe[src*="adservice"]','iframe[src*="amazon-adsystem"]',
   'iframe[src*="adnxs"]','iframe[src*="taboola"]','iframe[src*="outbrain"]','iframe[src*="criteo"]',
   '[class~="ad"]','[class~="ads"]','[class~="advert"]','[class~="advertisement"]','[class~="banner-ad"]','[class~="ad-banner"]',
   '[class~="ad-container"]','[class~="ad-wrapper"]','[class~="ad-box"]','[class~="ad-slot"]','[id~="ad"]','[id~="ads"]',
   '[class*="sponsored"]','[data-testid*="sponsored"]','a[href*="doubleclick.net"]','a[href*="googlesyndication"]'
  ].join(',');
  const AD_TOKEN=/(^|[\s_-])(ad|ads|advert|advertisement|sponsor|sponsored|promo-banner|popup-ad|float-ad|ad-float|ad-popup|interstitial)([\s_-]|$)/i;
  const AD_TEXT=/^(广告|贊助|赞助|sponsored|advertisement|ad)$/i;
  let adHidden=0;
  function hideAds(root){
    if(!cfg.adblock)return 0;
    let n=0;
    const scan=el=>{
      if(!el||el.nodeType!==1||el.closest('#xm-menu,#xm-toast,#xm-fab,.xm-bubble,.xm-wrap'))return;
      if(el.tagName==='IMG'&&isReadingImg(el))return; // 阅读页大图永不藏
      const tag=(el.id||'')+' '+(typeof el.className==='string'?el.className:'');
      const hit=el.matches&&el.matches(AD_SEL)||AD_TOKEN.test(tag);
      if(hit&&el.style.display!=='none'){
        const r=el.getBoundingClientRect();
        if(el.tagName==='IFRAME'||r.width>40||r.height>20){el.dataset.xmAd='1';el.style.setProperty('display','none','important');n++;}
      }
    };
    const base=root&&root.querySelectorAll?root:document;
    try{base.querySelectorAll(AD_SEL).forEach(scan);}catch(e){}
    // 弹窗浮层:fixed定位+含广告/推广字样+遮挡大半屏,藏之;普通登录/阅读弹窗不碰
    try{base.querySelectorAll('div,section,aside').forEach(el=>{
      if(el.closest('#xm-menu,#xm-toast,#xm-fab')||el.dataset.xmAd)return;
      const st=getComputedStyle(el);
      if(st.position!=='fixed'||st.display==='none')return;
      const r=el.getBoundingClientRect();
      if(r.width<innerWidth*0.55||r.height<innerHeight*0.25)return;
      const t=(el.textContent||'').slice(0,300);
      if(/广告|sponsored|advertisement|下载APP|打开APP|立即下载|领红包|点击领取/i.test(t)&&!el.querySelector('img')?.closest('.xm-wrap')){
        el.dataset.xmAd='1';el.style.setProperty('display','none','important');n++;}
    });}catch(e){}
    adHidden+=n;return n;
  }
  function restoreAds(){document.querySelectorAll('[data-xm-ad]').forEach(el=>{el.style.removeProperty('display');delete el.dataset.xmAd;});adHidden=0;}
  // 防跳转劫持(可开关,默认开):拦自动新窗口/广告域名跳转/透明浮层劫持点击/meta刷新;同站与登录支付放行
  const AD_HOST=/(doubleclick|googlesyndication|adservice|adnxs|taboola|outbrain|criteo|popads|popcash|propellerads|adsterra|hilltopads|clickadu|pushwoosh|onesignal\.com\/.*ad|ads\.|\/ads\/|ad\.doubleclick)/i;
  const ALLOW_HOST=/(accounts\.google|appleid\.apple|login|oauth|passport|pay|checkout|alipay|wechat|qq\.com|github\.com|vercel|railway)/i;
  let lastGesture=0,jumpBlocked=0,jumpToastAt=0;
  addEventListener('pointerdown',()=>{lastGesture=Date.now();},true);
  function jumpNote(what){jumpBlocked++;const now=Date.now();
    if(now-jumpToastAt>8000&&document.body){jumpToastAt=now;try{showToast('已拦截'+what+'（累计'+jumpBlocked+'次），设置里可关防跳转');}catch(e){}}}
  function badJump(url){
    if(!url)return false;
    try{const u=new URL(url,location.href);
      if(u.origin===location.origin)return false;
      if(ALLOW_HOST.test(u.hostname+u.pathname))return false;
      return AD_HOST.test(u.hostname+u.pathname+u.search);
    }catch(e){return /^javascript:/i.test(String(url));}
  }
  const _open=window.open;
  window.open=function(url,...rest){
    if(cfg.antijump&&(badJump(url)||Date.now()-lastGesture>1500)){
      jumpNote('自动弹窗新窗口');return null;}
    return _open.call(window,url,...rest);
  };
  document.addEventListener('click',e=>{
    if(!cfg.antijump)return;
    const a=e.target.closest&&e.target.closest('a[href]');
    // 透明全屏浮层劫持:点到的链接铺满屏幕且文字极少
    if(a){const r=a.getBoundingClientRect(),t=(a.textContent||'').trim();
      const overlay=r.width>innerWidth*0.8&&r.height>innerHeight*0.6&&t.length<8&&!a.querySelector('img');
      if(badJump(a.href)||overlay||/^javascript:/i.test(a.getAttribute('href')||'')){
        e.preventDefault();e.stopPropagation();
        if(overlay){a.dataset.xmAd='1';a.style.setProperty('display','none','important');}
        jumpNote(overlay?'透明浮层劫持点击':'广告跳转链接');return;}}
    // 非链接的透明遮罩点击劫持
    const el=e.target;
    if(el&&el!==document.body&&el.getBoundingClientRect){
      const r=el.getBoundingClientRect(),st=getComputedStyle(el);
      if(st.position==='fixed'&&r.width>innerWidth*0.85&&r.height>innerHeight*0.7
        &&parseFloat(st.opacity)<0.05&&!(el.textContent||'').trim()){
        e.preventDefault();e.stopPropagation();el.style.setProperty('display','none','important');
        jumpNote('透明遮罩劫持点击');}}
  },true);
  function killMetaRefresh(){
    if(!cfg.antijump)return;
    document.querySelectorAll('meta[http-equiv="refresh" i]').forEach(m=>{
      const c=m.getAttribute('content')||'';
      if(/url\s*=/i.test(c)){m.remove();jumpNote('自动跳转刷新');}});
  }
  let adT=null;
  function scheduleAds(){if(!cfg.adblock||adT)return;adT=setTimeout(()=>{adT=null;hideAds(document);},400);}
  // 液态玻璃界面：单悬浮钮展开菜单，不挡内容；功能与端点不变
  const style = document.createElement('style');
  style.textContent = `
  .xm-glass{background:rgba(255,255,255,.58);-webkit-backdrop-filter:blur(18px) saturate(1.8);backdrop-filter:blur(18px) saturate(1.8);border:1px solid rgba(255,255,255,.65);box-shadow:0 8px 28px rgba(15,23,42,.18),inset 0 1px 0 rgba(255,255,255,.85),inset 0 -1px 0 rgba(255,255,255,.25);color:#172033}
  @media (prefers-color-scheme:dark){.xm-glass{background:rgba(28,32,42,.55);border-color:rgba(255,255,255,.28);color:#f4f7fb;box-shadow:0 8px 28px rgba(0,0,0,.35),inset 0 1px 0 rgba(255,255,255,.35)}}
  #xm-fab{background:linear-gradient(135deg,rgba(255,126,182,.75),rgba(124,92,255,.65),rgba(56,189,248,.65));color:#fff;position:fixed;left:calc(100vw - 70px);top:calc(100vh - 98px - env(safe-area-inset-bottom));z-index:99999;width:52px;height:52px;display:flex;align-items:center;justify-content:center;border-radius:50%;font-size:19px;font-weight:700;cursor:grab;touch-action:none;user-select:none;-webkit-user-select:none;-webkit-tap-highlight-color:transparent;transition:transform .28s cubic-bezier(.34,1.56,.64,1),left .32s cubic-bezier(.34,1.4,.64,1),top .32s cubic-bezier(.34,1.4,.64,1)}
  #xm-fab:active{transform:scale(.94)} #xm-fab.open{transform:rotate(45deg)}
  #xm-fab.dragging{cursor:grabbing;transform:scale(1.08);transition:transform .15s}
  #xm-menu{position:fixed;z-index:99999;width:min(360px,calc(100vw - 24px));max-height:min(78dvh,760px);overflow-y:auto;overflow-x:hidden;-webkit-overflow-scrolling:touch;overscroll-behavior:contain;touch-action:pan-y;scrollbar-width:none;border-radius:22px;padding:11px;pointer-events:none;opacity:0;transform:translateY(14px) scale(.94);transform-origin:bottom right;transition:all .32s cubic-bezier(.34,1.45,.64,1)}
  #xm-menu.open{pointer-events:auto;opacity:1;transform:none}
  #xm-menu{box-sizing:border-box;padding:14px;max-width:calc(100vw - 20px);padding-bottom:calc(14px + env(safe-area-inset-bottom));}
  #xm-menu .xm-field,#xm-menu .xm-row,#xm-menu .xm-togs{min-width:0}
  #xm-menu select,#xm-menu input,#xm-menu textarea{max-width:100%;box-sizing:border-box}
  #xm-menu button,#xm-menu select{min-height:40px}
  @media(max-width:380px){#xm-menu{width:calc(100vw - 16px);left:8px!important;right:8px!important}.xm-foot{flex-wrap:wrap;gap:5px}}
  @media(orientation:landscape) and (max-height:500px){#xm-menu{max-height:88dvh;width:min(420px,calc(100vw - 20px))}}
  .xm-title{font-size:15px;font-weight:800;margin:0 2px 10px}
  .xm-row{display:flex;gap:8px}
  .xm-item{flex:1;padding:9px 4px;border-radius:16px;font-size:14px;font-weight:700;cursor:pointer;-webkit-tap-highlight-color:transparent;background:rgba(255,255,255,.45);border:1px solid rgba(255,255,255,.6);color:inherit;transition:transform .18s}
  @media (prefers-color-scheme:dark){.xm-item{background:rgba(255,255,255,.12);border-color:rgba(255,255,255,.22)}}
  .xm-item:active{transform:scale(.93)} .xm-row .xm-item:first-child{border-color:rgba(56,189,248,.7);box-shadow:inset 0 0 0 1px rgba(56,189,248,.35)} .xm-row .xm-item:last-child{border-color:rgba(167,139,250,.75);box-shadow:inset 0 0 0 1px rgba(167,139,250,.35)} .xm-set summary{color:#ff3d8a} .xm-seg button.on{background:linear-gradient(135deg,#ffd6e8,#dbeafe)} #xm-menu::-webkit-scrollbar{display:none}
  .xm-sec{font-size:11px;font-weight:700;opacity:.6;margin:13px 2px 7px}
  .xm-seg{display:flex;background:rgba(120,130,150,.18);border-radius:999px;padding:3px;gap:2px}
  .xm-seg button{flex:1;border:0;background:transparent;color:inherit;padding:7px 2px;border-radius:999px;font-size:12px;font-weight:600;cursor:pointer}
  .xm-seg button.on{background:rgba(255,255,255,.85);color:#172033;box-shadow:0 2px 8px rgba(0,0,0,.14)}
  @media (prefers-color-scheme:dark){.xm-seg button.on{background:rgba(255,255,255,.9)}}
  .xm-status{font-size:12px;line-height:1.7;margin:2px}
  .xm-dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;background:#f59e0b}
  .xm-dot.ok{background:#22c55e}.xm-dot.bad{background:#ef4444}
  .xm-cfg{display:flex;gap:8px}.xm-cfg label{flex:1;font-size:11px;font-weight:700;opacity:.75}
  .xm-cfg select{width:100%;margin-top:5px;padding:8px;border-radius:12px;border:1px solid rgba(255,255,255,.6);background:rgba(255,255,255,.55);color:#172033;font-size:13px;font-weight:600}
  .xm-tog{display:flex;justify-content:space-between;align-items:center;font-size:13px;font-weight:700;padding:8px 2px}
  .xm-sw{width:48px;height:28px;border-radius:999px;border:0;background:rgba(120,130,150,.35);position:relative;cursor:pointer;flex:none}
  .xm-sw:after{content:'';position:absolute;left:3px;top:3px;width:22px;height:22px;border-radius:50%;background:#fff;box-shadow:0 2px 6px rgba(0,0,0,.25);transition:left .22s}
  .xm-sw.on{background:#22c55e}.xm-sw.on:after{left:23px}
  .xm-srcin{font-size:10px;opacity:.65;word-break:break-all;line-height:1.5;margin:2px}
  #xm-toast{position:fixed;left:16px;right:16px;bottom:calc(92px + env(safe-area-inset-bottom));z-index:100000;border-radius:22px;padding:16px 18px;font-size:16px;line-height:1.55;opacity:0;transform:translateY(16px) scale(.97);pointer-events:none;transition:all .32s cubic-bezier(.34,1.4,.64,1);max-height:42vh;overflow:auto}
  #xm-toast.show{opacity:1;transform:none;pointer-events:auto}
  #xm-toast .xm-close{float:right;border:0;background:transparent;color:inherit;font-size:18px;opacity:.55;padding:0 0 4px 12px}
  .xm-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px}
  .xm-user{display:flex;align-items:center;gap:8px;font-size:14px;font-weight:700}
  .xm-ava{width:28px;height:28px;font-size:13px;border-radius:50%;background:linear-gradient(135deg,#ff7eb6,#ff3d8a);color:#fff;display:flex;align-items:center;justify-content:center;font-weight:800}
  .xm-simple{display:flex;align-items:center;gap:7px;font-size:13px;font-weight:700;color:#ff3d8a}
  .xm-lang{display:flex;align-items:center;gap:8px}.xm-lang label{flex:1}.xm-arrow{font-weight:800;opacity:.6}
  .xm-field{margin-top:10px}.xm-field select{width:100%;padding:12px;border-radius:16px;border:1px solid rgba(255,255,255,.6);background:rgba(255,255,255,.5);color:#172033;font-size:14px;font-weight:700}
  @media (prefers-color-scheme:dark){.xm-field select,.xm-cfg select{background:rgba(255,255,255,.14);color:#f4f7fb}}
  .xm-big{width:100%;margin-top:10px;padding:13px;border:0;border-radius:18px;background:linear-gradient(135deg,#ff5da2,#ff2e88);color:#fff;font-size:16px;font-weight:800;cursor:pointer;box-shadow:0 8px 22px rgba(255,46,136,.35)}
  .xm-big:active{transform:scale(.97)}
  .xm-foot{display:flex;justify-content:space-between;align-items:center;font-size:12px;opacity:.75;margin-top:12px}
  .xm-set{margin-top:10px}.xm-set summary{cursor:pointer;font-size:13px;font-weight:700;padding:6px 2px}
  #xm-menu.simple .xm-adv{display:none}
  .xm-dual{margin:4px 0 10px;line-height:1.55;font-size:.96em;word-break:break-word}
  .xm-dual-underline{border-bottom:2px solid rgba(255,46,136,.45);padding-bottom:3px}
  .xm-dual-highlight{background:rgba(255,220,90,.4);border-radius:6px;padding:3px 7px}
  .xm-dual-dashed{border:1.5px dashed rgba(124,92,255,.55);border-radius:10px;padding:6px 9px}
  .xm-dual-glass{background:rgba(255,255,255,.55);-webkit-backdrop-filter:blur(10px);backdrop-filter:blur(10px);border:1px solid rgba(255,255,255,.65);border-radius:12px;padding:7px 10px;box-shadow:0 4px 14px rgba(15,23,42,.12)}
  @media (prefers-color-scheme:dark){.xm-dual-glass{background:rgba(28,32,42,.55);border-color:rgba(255,255,255,.28)}.xm-dual-highlight{background:rgba(255,200,60,.28)}}
  .xm-font-noto{font-family:'Noto Sans CJK SC','PingFang SC',system-ui,sans-serif}
  .xm-font-round{font-family:'Yuanti SC','PingFang SC',system-ui,sans-serif}
  .xm-font-kai{font-family:'Kaiti SC','STKaiti',serif}
  .xm-font-smiley{font-family:'PingFang SC',system-ui,sans-serif;letter-spacing:.02em}
  #xm-viewer{position:fixed;inset:0;z-index:100001;background:rgba(10,12,20,.92);display:flex;flex-direction:column;align-items:center;justify-content:center;touch-action:pan-y}
  #xm-viewer img{max-width:100vw;max-height:82dvh;object-fit:contain;transition:transform .3s cubic-bezier(.34,1.4,.64,1)}
  #xm-viewer .xm-vbar{display:flex;gap:8px;margin-top:10px}
  #xm-viewer .xm-vbar button{padding:9px 16px;border-radius:999px;border:1px solid rgba(255,255,255,.4);background:rgba(255,255,255,.14);color:#fff;font-weight:700}
  @media (prefers-reduced-motion:reduce){#xm-fab,.xm-item,#xm-toast,#xm-viewer img{transition:none}}`;
  document.head.appendChild(style);
  ENDPOINTS.forEach(u=>{const l=document.createElement('link');l.rel='preconnect';l.href=u;document.head.appendChild(l);}); // 预连接省首译握手
  const toast = document.createElement('div'); toast.id = 'xm-toast'; toast.className = 'xm-glass';
  document.body.appendChild(toast);
  function showToast(t, onClose) {
    toast.innerHTML = '<button class="xm-close">✕</button>';
    toast.appendChild(document.createTextNode(t));
    toast.querySelector('.xm-close').onclick = () => { toast.classList.remove('show'); if(onClose)onClose(); };
    toast.classList.add('show');
  }
  const menu = document.createElement('div'); menu.id = 'xm-menu'; menu.className = 'xm-glass';
  menu.innerHTML = '<div class="xm-head"><div class="xm-user"><span class="xm-ava">满</span><span class="xm-state">三载体</span></div><div class="xm-simple">简洁<span class="xm-simple-sw"></span></div></div>' +
    '<div class="xm-cfg xm-lang"></div>' +
    '<button class="xm-big">开始翻译</button>' +
    '<div class="xm-row" style="margin-top:8px"></div>' +
    '<details class="xm-set xm-adv"><summary>⚙ 设置 · 更多</summary>' +
    '<div class="xm-field"><div class="xm-sec">普通文本翻译引擎</div><select class="xm-service"></select><div class="xm-status">漫画图片独立走服务器视觉链路：dots OCR → 视觉模型轮换 → Solar 文本翻译；异常译文再由 Qwen 复核。此选项不切换漫画模型。</div></div>' +
    '<div class="xm-field"><select class="xm-expert"></select></div>' +
    '<div class="xm-field"><select class="xm-dual-theme"></select></div>' +
    '<div class="xm-field"><select class="xm-font"></select></div><div class="xm-quote xm-status"></div>' +
    '<div class="xm-togs"></div>' +
    '<div class="xm-sec">翻译范围</div><div class="xm-seg" data-k="scope"></div>' +
    '<div class="xm-sec">更多工具</div><div class="xm-tools"></div>'+
    '<div class="xm-sec">发音词典</div><div class="xm-row"><input class="xm-word" placeholder="输入单词" style="flex:2;padding:9px;border-radius:14px;border:1px solid rgba(255,255,255,.6);background:rgba(255,255,255,.5);color:inherit"><button class="xm-item xm-dict">查词</button><button class="xm-item xm-speak">发音</button></div><div class="xm-dictout xm-status"></div>'+
    '<div class="xm-sec">历史收藏</div><div class="xm-hist xm-status"></div>'+
    '<div class="xm-sec">术语表（每行 原词=译词）</div><textarea class="xm-gloss" rows="3" style="width:100%;border-radius:14px;padding:8px;box-sizing:border-box;background:rgba(255,255,255,.5);color:inherit;border:1px solid rgba(255,255,255,.6)"></textarea>'+
    '<div class="xm-sec">离线缓存</div><div class="xm-offline xm-status"></div>'+
    '<div class="xm-sec">自定义后端（多个用 | 分割，留空用默认三载体）</div><div class="xm-row"><input class="xm-custom-ep" placeholder="https://你的后端" style="flex:2;padding:9px;border-radius:14px;border:1px solid rgba(255,255,255,.6);background:rgba(255,255,255,.5);color:inherit"><button class="xm-item xm-ep-save">保存</button></div>'+
    '<div class="xm-sec">语言包按需下载（日/韩/英核心，其余按需）</div><div class="xm-row"><select class="xm-pack-sel" style="flex:2;border-radius:12px;padding:8px;border:1px solid rgba(255,255,255,.6);background:rgba(255,255,255,.5);color:inherit"></select><button class="xm-item xm-pack-dl">下载</button></div><div class="xm-pack-list xm-status"></div>' +
    '<div class="xm-sec">清理</div><div class="xm-row"><button class="xm-item xm-clear-bub">清气泡</button><button class="xm-item xm-clear-cache">清缓存</button></div>' +
    '<div class="xm-sec">载体状态（仅探活，不代表模型已验证）</div><div class="xm-status"></div>' +
    '<div class="xm-sec">漫画诊断</div><div class="xm-status xm-manga-diag">尚无任务日志</div><div class="xm-row"><button class="xm-item xm-diag-copy">复制诊断</button><button class="xm-item xm-diag-clear">清除诊断</button></div>' +
    '<div class="xm-sec">出处</div><div class="xm-srcin"></div></details>' +
    '<div class="xm-foot xm-adv"><span>小满翻译</span><span>V 5.3.0 · Alt+T译 Alt+H原文 Alt+I输入框</span></div>';
  if(cfg.simple)menu.classList.add('simple');
  const row = menu.querySelector('.xm-row');
  function item(t, fn) { const b = document.createElement('button'); b.textContent = t; b.className = 'xm-item'; b.onclick = () => { menu.classList.remove('open'); fab.classList.remove('open'); fn(); }; row.appendChild(b); }
  item('漫画翻译', () => { mangaMode=true; watchImgs(); const c=collectChapter(); showToast('已提前读取整页 '+c.total+' 张漫画图批量预译，当前屏优先，快速滑动跟上'); });
  item('文本翻译', async () => {
    let s = String(getSelection()).trim(); if (!s) { s=(prompt('输入要翻译的文字')||'').trim(); if(!s)return; }
    const o=(await translateTexts([s]))[0];showToast(o);if(window.__xmHist)window.__xmHist(s,o);
  });
  const bigBtn=menu.querySelector('.xm-big');
  window.__xmBig=()=>{bigBtn.textContent=!hasTranslated?'开始翻译':(showingOriginal?'显示译文':'显示原文');};
  bigBtn.onclick=async()=>{
    if(!hasTranslated){ if(!enabled()){showToast('本站已关，在设置打开本站启用');return;}
      if(cfg.scope==='selection'){showToast('当前范围选中，先选中文字点文本翻译');return;}
      bigBtn.textContent='翻译中…'; const cnt=await translateFeed(document.body); mangaMode=true; watchImgs(); collectChapter(); window.__xmBig(); showToast(cnt?('文本译好 '+cnt+' 处，漫画滑动自动译'):'本页无可译文本，已开漫画翻译滑动试试'); return; }
    showingOriginal=!showingOriginal;
    doneNodes.forEach(x=>{x.nodeValue=showingOriginal?origMap.get(x):transMap.get(x);});document.querySelectorAll('.xm-bubble').forEach(e=>e.style.display=showingOriginal?'none':'flex');document.querySelectorAll('.xm-dual').forEach(e=>e.style.display=showingOriginal?'none':'');
    window.__xmBig();
  };
  const svc=menu.querySelector('.xm-service');
  [['auto','普通文本：自动（三载体）'],['ai','普通文本：AI翻译（服务器模型）'],['google','普通文本：谷歌'],['mymemory','普通文本：MyMemory'],['argos','普通文本：离线Argos·LibreTranslate']].forEach(([v,t])=>{
    const o=document.createElement('option');o.value=v;o.textContent=t;
    if((localStorage.getItem('xm-engine')||'auto')===v)o.selected=true;svc.appendChild(o);});
  svc.onchange=()=>{localStorage.setItem('xm-engine',svc.value);
    if(svc.value==='ai'&&!cfg.fine){cfg.fine=true;saveCfg();const f=menu.querySelector('.xm-fine-sw');if(f)f.classList.add('on');}
    showToast(svc.value==='ai'?'AI翻译已开：本地大模型较慢，超时自动切谷歌不中断':svc.value==='argos'?'离线Argos已开：无模型载体自动切谷歌不中断':'已切换翻译服务');};
  const exp=menu.querySelector('.xm-expert');
  ['通用','漫画','小说','科技','商务'].forEach(v=>{const o=document.createElement('option');o.value=v;o.textContent='AI专家：'+v;if(cfg.expert===v)o.selected=true;exp.appendChild(o);});
  exp.onchange=()=>{cfg.expert=exp.value;saveCfg();};
  const dth=menu.querySelector('.xm-dual-theme');
  [['underline','双语样式：粉色下划线'],['highlight','双语样式：黄色高亮'],['dashed','双语样式：紫色虚线框'],['glass','双语样式：液态玻璃卡']].forEach(([v,t])=>{
    const o=document.createElement('option');o.value=v;o.textContent=t;if(cfg.dualTheme===v)o.selected=true;dth.appendChild(o);});
  dth.onchange=()=>{cfg.dualTheme=dth.value;saveCfg();
    document.querySelectorAll('.xm-dual').forEach(e=>e.className='xm-dual xm-dual-'+cfg.dualTheme);
    if(!cfg.bilingual)showToast('双语样式已设,打开双语对照生效');};
  const fnt=menu.querySelector('.xm-font');
  [['noto','译文字体：思源黑体'],['round','译文字体：圆体'],['kai','译文字体：霞鹜文楷/楷体'],['smiley','译文字体：得意黑风']].forEach(([v,t])=>{
    const o=document.createElement('option');o.value=v;o.textContent=t;if(cfg.font===v)o.selected=true;fnt.appendChild(o);});
  const applyFont=()=>{document.querySelectorAll('.xm-dual,.xm-bubble').forEach(e=>{e.classList.remove('xm-font-noto','xm-font-round','xm-font-kai','xm-font-smiley');e.classList.add('xm-font-'+cfg.font);});};
  fnt.onchange=()=>{cfg.font=fnt.value;saveCfg();applyFont();showToast('译文字体已切换（用系统字体映射，不下载大字体包）');};
  const LANGS=[['zh-CN','中文(简体)'],['zh-TW','中文(繁体)'],['ja','日文(核心)'],['ko','韩文(核心)'],['en','英文(核心)'],['fr','法文(可下包)'],['de','德文(可下包)'],['es','西班牙文(可下包)'],['ru','俄文(可下包)']];
  const cfgEl=menu.querySelector('.xm-cfg');
  [['source','源语言',[['auto','自动'],...LANGS]],['target','目标语言',LANGS]].forEach(([k,label,opts])=>{
    const lab=document.createElement('label');lab.textContent=label;
    const sel=document.createElement('select');
    opts.forEach(([v,t])=>{const o=document.createElement('option');o.value=v;o.textContent=t;if(cfg[k]===v)o.selected=true;sel.appendChild(o);});
    sel.onchange=()=>{cfg[k]=sel.value;saveCfg();seenText=new WeakSet();mangaConfigVersion++;doneImgs=new WeakSet();queuedImgs=new WeakSet();mangaQ.forEach(im=>cancelMangaTask(im));mangaQ.length=0;mangaWaiting.clear();mangaTasks.clear();if(mangaMode||cfg.auto){watchImgs();collectChapter();}if(cfg.auto&&enabled())translateFeed(document.body);};
    lab.appendChild(sel);cfgEl.appendChild(lab);
  });
  const scopeSeg=menu.querySelector('[data-k=scope]');
  [['page','整页'],['title','标题'],['selection','选中']].forEach(([v,t])=>{
    const b=document.createElement('button');b.textContent=t;if(cfg.scope===v)b.className='on';
    b.onclick=()=>{cfg.scope=v;saveCfg();scopeSeg.querySelectorAll('button').forEach(x=>x.classList.remove('on'));b.classList.add('on');
      if(cfg.auto&&enabled()&&v!=='selection')translateFeed(document.body);};
    scopeSeg.appendChild(b);
  });
  const togs=menu.querySelector('.xm-togs');
  function toggle(label,get,set,cls,parent){const d=document.createElement('div');d.className='xm-tog';
    d.innerHTML='<span>'+label+'</span>';const b=document.createElement('button');
    b.className='xm-sw '+(cls||'')+(get()?' on':'');b.onclick=()=>{set(!get());b.classList.toggle('on',get());};
    d.appendChild(b);(parent||togs).appendChild(d);return b;}
  toggle('AI精翻',()=>cfg.fine,v=>{cfg.fine=v;saveCfg();
    if(v){localStorage.setItem('xm-engine','ai');svc.value='ai';showToast('AI精翻已开，多引擎交叉');}
    else if(localStorage.getItem('xm-engine')==='ai'){localStorage.setItem('xm-engine','auto');svc.value='auto';}},'xm-fine-sw');
  toggle('自动翻译',()=>cfg.auto,v=>{cfg.auto=v;saveCfg();
    if(v&&enabled()){mangaMode=true;translateFeed(document.body);watchImgs();showToast('自动翻译已开，文本+漫画滑动跟译');}});
  toggle('双语对照（段落）',()=>cfg.bilingual,v=>{cfg.bilingual=v;saveCfg();
    if(v){doneNodes.forEach(x=>{x.nodeValue=origMap.get(x);insertDual(x,transMap.get(x));});showToast('双语对照已开:原文保留,译文成块在段落后');}
    else{removeDuals();doneNodes.forEach(x=>{if(!showingOriginal)x.nodeValue=transMap.get(x);});}});
  toggle('本站启用',()=>enabled(),v=>{setSiteOff(!v);fab.style.opacity=v?'1':'.45';
    if(v&&cfg.auto){translateFeed(document.body);watchImgs();}});
  toggle('广告拦截',()=>cfg.adblock,v=>{cfg.adblock=v;saveCfg();
    if(v){const n=hideAds(document);showToast('广告拦截已开，隐藏 '+n+' 处');}
    else{restoreAds();showToast('广告拦截已关，已恢复');}});
  toggle('防跳转弹窗',()=>cfg.antijump,v=>{cfg.antijump=v;saveCfg();
    showToast(v?'防跳转已开：自动弹窗/广告跳转/浮层劫持全拦':'防跳转已关');});
  toggle('划词自动翻译',()=>cfg.selAuto,v=>{cfg.selAuto=v;saveCfg();showToast(v?'划词自动翻译已开:选中文字即译':'划词自动翻译已关');});
  toggle('输入框翻译（结尾///触发）',()=>cfg.inputTr,v=>{cfg.inputTr=v;saveCfg();showToast(v?'输入框翻译已开:中文结尾打///变英文':'输入框翻译已关');});
  toggle('敏感信息脱敏',()=>cfg.mask,v=>{cfg.mask=v;saveCfg();showToast(v?'脱敏已开:邮箱/手机/银行卡号不发给翻译服务':'脱敏已关');});
  toggle('长按段落翻译',()=>cfg.longPress,v=>{cfg.longPress=v;saveCfg();showToast(v?'长按段落翻译已开':'长按段落翻译已关');});
  toggle('客户端OCR抢跑（易乱码）',()=>cfg.clientOcr,v=>{cfg.clientOcr=v;saveCfg();showToast(v?'OCR抢跑已开：先上临时层，视觉精修覆盖':'OCR抢跑已关：只用视觉精修，乱码更少');});
  // 语言包UI(mobile版)
  const packSel=menu.querySelector('.xm-pack-sel');
  Object.keys(OCR_LANG_MAP).forEach(k=>{const o=document.createElement('option');o.value=k;o.textContent=k+' ('+OCR_LANG_MAP[k]+')';packSel.appendChild(o);});
  async function renderPacks(){const el=menu.querySelector('.xm-pack-list');const keys=await listPacks();el.textContent='';
    if(!keys.length){el.textContent='已缓存语言包：无（按需下载）';return;}
    el.appendChild(document.createTextNode('已缓存：'));
    keys.forEach(code=>{const a=document.createElement('button');a.textContent=code+' ×';
      a.style.cssText='margin:2px;padding:2px 6px;border-radius:8px;border:1px solid rgba(0,0,0,.15);background:rgba(255,255,255,.6);font-size:11px;cursor:pointer';
      a.onclick=async()=>{await deletePack(code);renderPacks();};el.appendChild(a);});}
  menu.querySelector('.xm-pack-dl').onclick=async()=>{const lang=packSel.value;showToast('正在下载语言包 '+lang+' …');
    try{await ensureLangPack(lang);await renderPacks();showToast('语言包 '+lang+' 已缓存到本地');}
    catch(e){showToast('下载失败：'+e.message);}};
  renderPacks();
  menu.querySelector('.xm-clear-bub').onclick=()=>{document.querySelectorAll('.xm-bubble').forEach(e=>e.remove());showToast('已清除当前页气泡');};
  const diagEl=menu.querySelector('.xm-manga-diag');
  const renderMangaDiag=()=>{try{const a=JSON.parse(localStorage.getItem('xm-manga-diag')||'[]');diagEl.textContent=a.slice(-8).map(x=>new Date(x.at).toLocaleTimeString()+' · '+x.stage+' · '+x.status+(x.detail?' · '+x.detail:'')).join('\n')||'尚无任务日志';diagEl.style.whiteSpace='pre-wrap';}catch(e){diagEl.textContent='诊断日志读取失败';}};
  menu.querySelector('.xm-diag-copy').onclick=async()=>{const t=localStorage.getItem('xm-manga-diag')||'[]';try{await navigator.clipboard.writeText(t);showToast('诊断日志已复制');}catch(e){showToast(t.slice(-1200));}};
  menu.querySelector('.xm-diag-clear').onclick=()=>{localStorage.removeItem('xm-manga-diag');renderMangaDiag();showToast('诊断日志已清除');};
  renderMangaDiag();
  menu.querySelector('.xm-clear-cache').onclick=()=>{localStorage.removeItem('xm-tr-cache');localStorage.removeItem('xm-manga-cache');
    Object.keys(cache).forEach(k=>delete cache[k]);Object.keys(mangaCache).forEach(k=>delete mangaCache[k]);try{localStorage.removeItem('xm-manga-diag');}catch(e){}showToast('缓存已清空；已完成标记在刷新页面后重置');};
  const ssw=document.createElement('button');ssw.className='xm-sw'+(cfg.simple?' on':'');
  ssw.onclick=()=>{cfg.simple=!cfg.simple;saveCfg();ssw.classList.toggle('on',cfg.simple);menu.classList.toggle('simple',cfg.simple);};
  menu.querySelector('.xm-simple-sw').appendChild(ssw);
  
  // 更多工具:视频字幕/截图图片/PDF/语音,全在折叠设置
  const hist=JSON.parse(localStorage.getItem('xm-history')||'[]');
  const saveHist=(src,dst)=>{hist.unshift({src,dst,fav:false,t:Date.now()});localStorage.setItem('xm-history',JSON.stringify(hist.slice(0,50)));renderHist();};
  function renderHist(){const el=menu.querySelector('.xm-hist');if(!el)return;
    el.replaceChildren();
    if(!hist.length){el.textContent='暂无历史';return;}
    hist.slice(0,8).forEach((h,i)=>{const row=document.createElement('div');
      row.append(document.createTextNode((h.fav?'★':'☆')+' '+String(h.src||'').slice(0,24)+' → '+String(h.dst||'').slice(0,24)+' '));
      const a=document.createElement('a');a.href='#';a.dataset.i=String(i);a.className='xm-fav';a.textContent='收藏';
      a.onclick=e=>{e.preventDefault();hist[i].fav=!hist[i].fav;localStorage.setItem('xm-history',JSON.stringify(hist));renderHist();};
      row.appendChild(a);el.appendChild(row);});
    const c=document.createElement('a');c.href='#';c.className='xm-hclear';c.textContent='清空历史';
    c.onclick=e=>{e.preventDefault();hist.length=0;localStorage.removeItem('xm-history');renderHist();};el.appendChild(c);
  }
  const toolsEl=menu.querySelector('.xm-tools');toolsEl.style.cssText='display:grid;grid-template-columns:1fr 1fr;gap:8px';
  function tool(t,fn){const b=document.createElement('button');b.className='xm-item';b.textContent=t;b.onclick=fn;toolsEl.appendChild(b);}
  let subOn=false;
  tool('🎬 视频字幕',()=>{
    const v=document.querySelector('video');if(!v){showToast('本页没有视频');return;}
    if(!v.textTracks||!v.textTracks.length){showToast('此视频无字幕轨，无法翻译字幕');return;}
    subOn=!subOn;let ov=document.getElementById('xm-sub');
    if(!ov){ov=document.createElement('div');ov.id='xm-sub';ov.className='xm-glass';ov.style.cssText='position:fixed;left:16px;right:16px;bottom:110px;z-index:100000;border-radius:16px;padding:10px 14px;text-align:center;font-size:16px;font-weight:700';document.body.appendChild(ov);}
    ov.style.display=subOn?'block':'none';
    [...v.textTracks].forEach(tr=>{tr.mode='hidden';tr.oncuechange=async()=>{if(!subOn)return;const c=tr.activeCues&&tr.activeCues[0];if(c){const orig=c.text.replace(/<[^>]+>/g,'').trim();
      const tr2=(await translateTexts([orig]))[0];
      ov.innerHTML='';const d1=document.createElement('div');d1.style.cssText='font-size:13px;opacity:.75;font-weight:500';d1.textContent=orig;
      const d2=document.createElement('div');d2.textContent=tr2;ov.appendChild(d1);ov.appendChild(d2);}};});
    showToast(subOn?'视频字幕翻译已开':'视频字幕翻译已关');});
  function pickFile(accept,fn){const i=document.createElement('input');i.type='file';i.accept=accept;i.onchange=()=>i.files[0]&&fn(i.files[0]);i.click();}
  tool('🖼 截图/图片',()=>pickFile('image/*',async f=>{
    showToast('图片识别翻译中…');
    const b64=await new Promise(r=>{const fr=new FileReader();fr.onload=()=>r(fr.result.split(',')[1]);fr.readAsDataURL(f);});
    try{const j=await (await api('/manga',Object.assign({image_b64:b64,source:cfg.source,target:cfg.target},ctxPayload(null)),0,45000,1)).json();
      const txt=(j.items||[]).map(x=>x.text+' → '+x.translation).join('\n');showToast(txt||'未识别到文字');if(txt)saveHist(f.name,txt.slice(0,80));}
    catch(e){showToast('图片翻译失败：'+e.message);}}));
  tool('📄 PDF翻译',()=>pickFile('application/pdf',async f=>{
    showToast('PDF解析中…');
    try{const lib=await import('https://cdnjs.cloudflare.com/ajax/libs/pdf.js/4.2.67/pdf.min.mjs');
      lib.GlobalWorkerOptions.workerSrc='https://cdnjs.cloudflare.com/ajax/libs/pdf.js/4.2.67/pdf.worker.min.mjs';
      const pdf=await lib.getDocument({data:await f.arrayBuffer()}).promise;let txt='';
      for(let n=1;n<=Math.min(pdf.numPages,10);n++){const pg=await pdf.getPage(n);const tc=await pg.getTextContent();txt+=tc.items.map(x=>x.str).join(' ')+'\n';}
      const chunks=txt.match(/.{1,800}/gs)||[];const out=await translateTexts(chunks.slice(0,10));
      showToast(out.join('\n')||'PDF无可提取文字（扫描版请用图片翻译）');saveHist(f.name,(out[0]||'').slice(0,80));}
    catch(e){showToast('PDF翻译失败：'+e.message);}}));
  tool('📚 EPUB翻译',()=>pickFile('.epub,application/epub+zip',async f=>{
    showToast('EPUB解析中…');
    try{
      if(!window.JSZip)await new Promise((res,rej)=>{const sc=document.createElement('script');
        sc.src='https://cdnjs.cloudflare.com/ajax/libs/jszip/3.10.1/jszip.min.js';sc.onload=res;sc.onerror=rej;document.head.appendChild(sc);});
      const zip=await window.JSZip.loadAsync(await f.arrayBuffer());
      const names=Object.keys(zip.files).filter(n=>/\.(xhtml|html|htm)$/i.test(n)).sort().slice(0,8);
      let txt='';
      for(const n of names){const html=await zip.files[n].async('string');
        const doc=new DOMParser().parseFromString(html,'text/html');
        txt+=(doc.body?doc.body.textContent:'').replace(/\s+/g,' ')+'\n';}
      txt=txt.trim();if(!txt){showToast('EPUB无可提取文字');return;}
      const chunks=txt.match(/.{1,800}/gs)||[];const out=await translateTexts(chunks.slice(0,10));
      showToast(out.join('\n'));saveHist(f.name,(out[0]||'').slice(0,80));}
    catch(e){showToast('EPUB翻译失败：'+e.message);}}));
  // Noctra开源思路自研:字幕文件(SRT/VTT/ASS)解析翻译并导出双语SRT(FFmpeg/mpv字幕思路,浏览器端实现)
  function parseSubs(txt,name){
    const cues=[];
    if(/\.ass$/i.test(name)||/\[Events\]/i.test(txt)){
      txt.split(/\r?\n/).forEach(l=>{const m=l.match(/^Dialogue:[^,]*,([^,]+),([^,]+),[^,]*,[^,]*,[^,]*,[^,]*,[^,]*,[^,]*,(.*)$/);
        if(m)cues.push({start:m[1].trim(),end:m[2].trim(),text:m[3].replace(/\{[^}]*\}/g,'').replace(/\\N/g,' ').trim()});});
    }else{
      const blocks=txt.replace(/\r/g,'').split(/\n\n+/);
      blocks.forEach(b=>{const lines=b.split('\n').filter(x=>x.trim());
        const ti=lines.findIndex(x=>x.includes('-->'));if(ti<0)return;
        const tm=lines[ti].match(/(\S+)\s*-->\s*(\S+)/);if(!tm)return;
        const text=lines.slice(ti+1).join(' ').replace(/<[^>]+>/g,'').trim();
        if(text)cues.push({start:tm[1],end:tm[2],text});});
    }
    return cues.filter(c=>c.text);
  }
  function toSrtTime(t){t=String(t).trim();
    let m=t.match(/^(\d+):(\d{2}):(\d{2})[.,](\d+)$/);
    if(m)return m[1].padStart(2,'0')+':'+m[2]+':'+m[3]+','+(m[4]+'00').slice(0,3);
    m=t.match(/^(\d+):(\d{2})[.,](\d+)$/);
    if(m)return '00:'+m[1].padStart(2,'0')+':'+m[2]+','+(m[3]+'00').slice(0,3);
    return '00:00:00,000';}
  tool('📝 字幕文件译',()=>pickFile('.srt,.vtt,.ass,text/plain',async f=>{
    showToast('字幕解析中…');
    try{const txt=await f.text();const cues=parseSubs(txt,f.name);
      if(!cues.length){showToast('没解析到字幕条（支持SRT/VTT/ASS）');return;}
      const cap=cues.slice(0,300);
      const out=await translateTexts(cap.map(c=>c.text));
      const srt=cap.map((c,i)=>(i+1)+'\n'+toSrtTime(c.start)+' --> '+toSrtTime(c.end)+'\n'+c.text+'\n'+out[i]).join('\n\n');
      const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([srt],{type:'text/plain;charset=utf-8'}));
      a.download=f.name.replace(/\.(srt|vtt|ass)$/i,'')+'-双语.srt';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),4000);
      showToast('双语字幕已生成下载：'+cap.length+'条'+(cues.length>300?'（先译前300条）':''));
      saveHist(f.name,'字幕'+cap.length+'条');}
    catch(e){showToast('字幕翻译失败：'+e.message);}}));
  // 视频截帧翻译(FFmpeg抽帧思路):截当前画面走漫画视觉识别
  tool('🎞 视频截帧译',async()=>{
    const v=document.querySelector('video');if(!v){showToast('本页没有视频');return;}
    try{const W=Math.min(720,v.videoWidth||720),H=Math.round(W*(v.videoHeight||405)/(v.videoWidth||720));
      const cv=document.createElement('canvas');cv.width=W;cv.height=H;cv.getContext('2d').drawImage(v,0,0,W,H);
      const b64=cv.toDataURL('image/jpeg',0.72).split(',')[1];showToast('截帧识别翻译中…');
      const j=await (await api('/manga',Object.assign({image_b64:b64,source:cfg.source,target:cfg.target},ctxPayload(null)),0,45000,1)).json();
      const txt=(j.items||[]).map(x=>x.text+' → '+x.translation).join('\n');
      showToast(txt||'这一帧没识别到文字');if(txt)saveHist('视频截帧',txt.slice(0,80));}
    catch(e){showToast('截帧失败（跨域视频不许截帧）：'+e.message);}});
  // M3MONs融合:嵌字样式开关(本地流水线RT-DETR+manga-ocr+Solar+LaMa擦字排版在云端VM,插件端用同款排版样式)
  tool('🧩 嵌字样式',()=>{cfg.typeset=!cfg.typeset;saveCfg();
    document.querySelectorAll('.xm-bubble.xm-final').forEach(e=>{
      if(cfg.typeset){e.style.background='transparent';e.style.border='none';e.style.boxShadow='none';e.style.backdropFilter='none';e.style.webkitBackdropFilter='none';e.style.textShadow='0 0 3px #fff,0 0 3px #fff,0 0 5px #fff,1px 1px 0 #fff,-1px -1px 0 #fff';}
      else{e.style.background='rgba(255,255,255,.88)';e.style.border='1px solid rgba(255,126,182,.5)';e.style.boxShadow='0 2px 8px rgba(0,0,0,.12)';e.style.textShadow='none';}});
    showToast(cfg.typeset?'嵌字样式已开：透明底黑字白描边，贴进原气泡':'嵌字样式已关：恢复玻璃气泡');});
  // Libre融合(AGPL-3.0-or-later,署名见文件头):四开关,旧功能全保留
  tool('🔇 拟声词门控',()=>{cfg.sfxGate=!cfg.sfxGate;saveCfg();showToast(cfg.sfxGate?'拟声词门控开：拟声词不盖译文，保留原画':'拟声词门控关：全部翻译');});
  tool('🧽 擦字填充',()=>{cfg.eraseFill=!cfg.eraseFill;saveCfg();showToast(cfg.eraseFill?'擦字填充开：白底盖住原文再嵌字（快阶梯填充级）':'擦字填充关：恢复玻璃气泡');});
  tool('✏️ 气泡编辑',()=>{cfg.bubbleEdit=!cfg.bubbleEdit;saveCfg();
    document.querySelectorAll('.xm-bubble').forEach(e=>{e.style.pointerEvents=cfg.bubbleEdit?'auto':'none';
      e.onclick=cfg.bubbleEdit?ev=>{ev.stopPropagation();e.remove();showToast('已删该气泡（气泡编辑）');}:null;});
    showToast(cfg.bubbleEdit?'气泡编辑开：点气泡删除误译':'气泡编辑关');});
  tool('📖 系列术语表',()=>{const g=glossary();const cur=Object.keys(g).map(k=>k+'='+g[k]).join(',');
    const v=prompt('术语表（译文替换，逗号分隔，如：小明=阿明,老师=先生；清空=删除）',cur);
    if(v===null)return;const o={};v.split(/[,，]/).forEach(x=>{const i=x.indexOf('=');if(i>0)o[x.slice(0,i).trim()]=x.slice(i+1).trim();});
    try{localStorage.setItem('xm-glossary',JSON.stringify(o));}catch(e){}
    showToast('术语表已存 '+Object.keys(o).length+' 条，后续译文自动替换');});
  // Koharu思路精简版(MIT OR Apache-2.0,借思路自研,署名见文件头):五工具,旧功能全保留
  tool('↕️ 竖排嵌字',()=>{cfg.vertical=!cfg.vertical;saveCfg();
    document.querySelectorAll('.xm-bubble.xm-final').forEach(e=>{
      const tall=(e.offsetHeight||0)>(e.offsetWidth||0)*1.15;
      e.style.writingMode=(cfg.vertical&&tall)?'vertical-rl':'';
      e.style.textOrientation=(cfg.vertical&&tall)?'upright':'';});
    showToast(cfg.vertical?'竖排嵌字开：高气泡竖排中文，横气泡不变':'竖排嵌字关：全部横排');});
  tool('📝 校对改译',()=>{cfg.proof=!cfg.proof;saveCfg();
    document.querySelectorAll('.xm-bubble').forEach(e=>{if(cfg.proof)proofBind(e);else{e.style.pointerEvents=cfg.bubbleEdit?'auto':'none';e.onclick=null;}});
    showToast(cfg.proof?'校对开：点气泡改译文并记住，下次自动用修正版':'校对关');});
  tool('🔢 阅读顺序',()=>{cfg.orderBadge=!cfg.orderBadge;saveCfg();
    document.querySelectorAll('.xm-order').forEach(e=>e.remove());
    if(cfg.orderBadge){let n=0;
      document.querySelectorAll('.xm-wrap').forEach(w=>{
        readingOrder([...w.querySelectorAll('.xm-bubble.xm-final')]).forEach(e=>{n++;
          const b=document.createElement('span');b.className='xm-order';b.textContent=n;
          b.style.cssText='position:absolute;left:-6px;top:-6px;background:#ff7eb6;color:#fff;font-size:10px;font-weight:700;border-radius:50%;width:16px;height:16px;display:flex;align-items:center;justify-content:center;z-index:10000;pointer-events:none';
          e.appendChild(b);});});
      showToast(n?('阅读顺序已标 '+n+' 个气泡（右到左、自上而下）'):'本页还没有译好的气泡');}
    else showToast('阅读顺序编号已关');});
  tool('💾 导出本页',async()=>{
    const wraps=[...document.querySelectorAll('.xm-wrap')].filter(w=>w.querySelector('.xm-bubble.xm-final'));
    if(!wraps.length){showToast('本页还没有译好的漫画图');return;}
    const vis=w=>{const r=w.getBoundingClientRect();return Math.max(0,Math.min(innerHeight,r.bottom)-Math.max(0,r.top));};
    wraps.sort((a,b)=>vis(b)-vis(a));
    const wrap=wraps[0],img=wrap.querySelector('img');
    const bubbles=readingOrder([...wrap.querySelectorAll('.xm-bubble.xm-final')]);
    const dl=(blob,name)=>{const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),4000);};
    try{ // Koharu导出精简:原图+译文气泡合成PNG(跨域污染时落回校对稿)
      const bmp=await createImageBitmap(await (await fetch(img.currentSrc||img.src)).blob());
      const W=Math.min(1600,bmp.width),H=Math.round(bmp.height*W/bmp.width);
      const cv=document.createElement('canvas');cv.width=W;cv.height=H;
      const cx=cv.getContext('2d');cx.drawImage(bmp,0,0,W,H);
      bubbles.forEach(e=>{
        const x=(parseFloat(e.style.left)||0)/100*W,y=(parseFloat(e.style.top)||0)/100*H;
        const w=(parseFloat(e.style.width)||10)/100*W,h=(parseFloat(e.style.height)||8)/100*H;
        cx.fillStyle='rgba(255,255,255,.94)';cx.beginPath();
        if(cx.roundRect)cx.roundRect(x,y,w,h,10);else cx.rect(x,y,w,h);cx.fill();
        cx.fillStyle='#111';cx.textAlign='center';cx.textBaseline='middle';
        const txt=e.dataset.xmTrans||e.textContent;
        let fs=Math.max(11,Math.min(26,w/6));cx.font='700 '+fs+'px sans-serif';
        const per=Math.max(2,Math.floor((w-8)/fs)),lines=[];
        for(let i=0;i<txt.length;i+=per)lines.push(txt.slice(i,i+per));
        while(lines.length*fs*1.25>h-4&&fs>9){fs-=1;cx.font='700 '+fs+'px sans-serif';}
        lines.forEach((ln,i)=>cx.fillText(ln,x+w/2,y+h/2+(i-(lines.length-1)/2)*fs*1.25));});
      cv.toBlob(b=>{if(b){dl(b,'xiaoman-page.png');showToast('已导出本页译图 PNG');}else throw new Error('导出失败');},'image/png');
    }catch(err){
      const txt=bubbles.map((e,i)=>(i+1)+'. '+(e.dataset.xmOrig||'')+' → '+(e.dataset.xmTrans||e.textContent)).join('\n');
      dl(new Blob([txt],{type:'text/plain;charset=utf-8'}),'xiaoman-proof.txt');
      showToast('图片跨域不能合成，已导出校对稿 TXT');}});
  tool('🗂 项目存档',()=>{
    const data={app:'xiaoman-translate',version:'5.3.0',url:location.href,at:new Date().toISOString(),
      proof:proofMap(),glossary:glossary(),
      bubbles:[...document.querySelectorAll('.xm-bubble.xm-final')].map(e=>({orig:e.dataset.xmOrig||'',trans:e.dataset.xmTrans||e.textContent,left:e.style.left,top:e.style.top}))};
    const a=document.createElement('a');
    a.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
    a.download='xiaoman-project.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),4000);
    showToast('项目已存档：校对 '+Object.keys(data.proof).length+' 条、气泡 '+data.bubbles.length+' 个');});

  // Kites融合(GPL-3.0-or-later,署名见文件头):六工具,旧功能全保留
  tool('🎨 字色匹配',()=>{cfg.colorMatch=!cfg.colorMatch;saveCfg();
    if(cfg.colorMatch)document.querySelectorAll('.xm-wrap').forEach(w=>{const img=w.querySelector('img');if(!img)return;
      w.querySelectorAll('.xm-bubble.xm-final').forEach(e=>{const box=[(parseFloat(e.style.left)||0)*10,(parseFloat(e.style.top)||0)*10,((parseFloat(e.style.left)||0)+(parseFloat(e.style.width)||10))*10,((parseFloat(e.style.top)||0)+(parseFloat(e.style.height)||8))*10];
        const bg=sampleBg(img,box);if(bg){e.style.background='rgba('+bg[0]+','+bg[1]+','+bg[2]+',.94)';e.style.color=pickFg(bg);e.style.border='none';}});});
    showToast(cfg.colorMatch?'字色匹配开：采样气泡底色，字色自动黑/白达标':'字色匹配关（新译气泡恢复默认）');});
  tool('📐 气泡扩容',()=>{cfg.bubbleFit=!cfg.bubbleFit;saveCfg();showToast(cfg.bubbleFit?'气泡扩容开：长译文气泡自动扩框防小字挤压':'气泡扩容关');});
  tool('👀 长按看原图',()=>{cfg.peek=!cfg.peek;saveCfg();
    document.querySelectorAll('.xm-bubble').forEach(e=>{if(cfg.peek)peekBind(e);else if(!cfg.proof&&!cfg.bubbleEdit)e.style.pointerEvents='none';});
    showToast(cfg.peek?'长按看原图开：按住气泡看原文，松手恢复':'长按看原图关');});
  tool('🈁 注音过滤',()=>{cfg.furigana=!cfg.furigana;saveCfg();showToast(cfg.furigana?'注音过滤开：小字假名注音不成气泡':'注音过滤关');});
  tool('📦 整章ZIP导出',()=>{
    const wraps=[...document.querySelectorAll('.xm-wrap')].filter(w=>w.querySelector('.xm-bubble.xm-final'));
    if(!wraps.length){showToast('本页还没有译好的漫画图');return;}
    const enc=new TextEncoder(),files=[];
    wraps.forEach((w,i)=>{const bs=readingOrder([...w.querySelectorAll('.xm-bubble.xm-final')]);
      const txt=bs.map((e,j)=>(j+1)+'. '+(e.dataset.xmOrig||'')+' → '+(e.dataset.xmTrans||e.textContent)).join('\n');
      files.push({name:'page-'+String(i+1).padStart(3,'0')+'.txt',data:enc.encode(txt)});});
    files.push({name:'project.json',data:enc.encode(JSON.stringify({app:'xiaoman-translate',version:'5.3.0',url:location.href,at:new Date().toISOString(),proof:proofMap(),glossary:glossary()},null,2))});
    const a=document.createElement('a');a.href=URL.createObjectURL(zipStore(files));a.download='xiaoman-chapter.zip';a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),4000);
    showToast('整章已导出 ZIP：'+wraps.length+' 页校对稿+项目存档');});
  tool('✂️ 裁剪翻译',()=>{
    showToast('在漫画图上拖动框选要译的区域');
    const ov=document.createElement('div');
    ov.style.cssText='position:fixed;inset:0;z-index:100000;background:rgba(0,0,0,.25);touch-action:none';
    const sel=document.createElement('div');
    sel.style.cssText='position:absolute;border:2px dashed #ff7eb6;background:rgba(255,126,182,.15);display:none';
    ov.appendChild(sel);document.body.appendChild(ov);
    let sx=0,sy=0;
    const pos=e=>{const t=e.touches?e.touches[0]:e;return[t.clientX,t.clientY];};
    ov.addEventListener('touchstart',e=>{e.preventDefault();[sx,sy]=pos(e);sel.style.display='block';},{passive:false});
    ov.addEventListener('touchmove',e=>{e.preventDefault();const[x,y]=pos(e);
      sel.style.left=Math.min(sx,x)+'px';sel.style.top=Math.min(sy,y)+'px';
      sel.style.width=Math.abs(x-sx)+'px';sel.style.height=Math.abs(y-sy)+'px';},{passive:false});
    ov.addEventListener('touchend',async e=>{const t=e.changedTouches[0],x1=Math.min(sx,t.clientX),y1=Math.min(sy,t.clientY),x2=Math.max(sx,t.clientX),y2=Math.max(sy,t.clientY);
      ov.remove();
      if(x2-x1<30||y2-y1<30){showToast('框选太小，已取消');return;}
      const img=[...document.querySelectorAll('img')].filter(im=>{const r=im.getBoundingClientRect();return r.width>80&&x1>=r.left-4&&x2<=r.right+4&&y1>=r.top-4&&y2<=r.bottom+4;})[0];
      if(!img){showToast('框选区域不在漫画图内');return;}
      try{const r=img.getBoundingClientRect(),natW=img.naturalWidth||r.width,natH=img.naturalHeight||r.height;
        const cx0=(x1-r.left)/r.width*natW,cy0=(y1-r.top)/r.height*natH,cw=(x2-x1)/r.width*natW,ch=(y2-y1)/r.height*natH;
        const W=Math.min(720,Math.round(cw)),H=Math.max(1,Math.round(ch*W/cw));
        const cv=document.createElement('canvas');cv.width=W;cv.height=H;
        cv.getContext('2d').drawImage(img,cx0,cy0,cw,ch,0,0,W,H);
        showToast('裁剪区域识别翻译中…');
        const j=await (await api('/manga',Object.assign({image_b64:cv.toDataURL('image/jpeg',0.72).split(',')[1],source:cfg.source,target:cfg.target},ctxPayload(null)),0,45000,1)).json();
        const txt=(j.items||[]).map(x=>x.text+' → '+x.translation).join('\n');
        showToast(txt||'框选区域没识别到文字');if(txt)saveHist('裁剪翻译',txt.slice(0,80));
      }catch(err){showToast('裁剪翻译失败（跨域图不许裁剪）：'+err.message);}});});
  // 图片查看器(PhotoSwipe思路自研):整页大图左右滑/双击放大/译当前图
  tool('🖼 图片查看器',()=>{
    const imgs=[...document.querySelectorAll('img')].filter(im=>(im.clientWidth||0)>120&&(im.currentSrc||im.src));
    if(!imgs.length){showToast('本页没有大图');return;}
    let idx=0,zoom=false;
    const ov=document.createElement('div');ov.id='xm-viewer';
    ov.innerHTML='<img alt=""><div class="xm-vbar"><button data-a="prev">‹ 上一张</button><button data-a="tr">译这张</button><button data-a="next">下一张 ›</button><button data-a="close">关闭</button></div><div style="color:#fff;opacity:.7;font-size:12px;margin-top:6px" class="xm-vcnt"></div>';
    const im=ov.querySelector('img'),cnt=ov.querySelector('.xm-vcnt');
    const show=()=>{im.src=imgs[idx].currentSrc||imgs[idx].src;im.style.transform=zoom?'scale(1.8)':'';cnt.textContent=(idx+1)+' / '+imgs.length+'（双击放大，左右滑切换）';};
    let tx=null;
    ov.addEventListener('touchstart',e=>{tx=e.touches[0].clientX;},{passive:true});
    ov.addEventListener('touchend',e=>{if(tx==null)return;const dx=e.changedTouches[0].clientX-tx;tx=null;
      if(Math.abs(dx)>50){idx=(idx+(dx<0?1:-1)+imgs.length)%imgs.length;zoom=false;show();}},{passive:true});
    im.ondblclick=()=>{zoom=!zoom;show();};
    ov.querySelector('.xm-vbar').onclick=e=>{const a=e.target.dataset&&e.target.dataset.a;if(!a)return;
      if(a==='close')ov.remove();
      else if(a==='prev'){idx=(idx-1+imgs.length)%imgs.length;zoom=false;show();}
      else if(a==='next'){idx=(idx+1)%imgs.length;zoom=false;show();}
      else if(a==='tr'){ov.remove();mangaMode=true;translateImg(imgs[idx]);showToast('正在翻译这张图…');}};
    document.body.appendChild(ov);show();});
  // 片名解析找字幕(parse-torrent-title思路自研):从标题提取片名季集,跳ASSRT/Bangumi搜索(只跳转不抓取)
  tool('🎬 找字幕/番剧',()=>{
    const raw=(document.title||'').replace(/\.(mkv|mp4|avi|mov|webm)$/i,'');
    const se=raw.match(/S(\d{1,2})E(\d{1,3})/i);
    const name=raw.replace(/[\[\(].*?[\]\)]/g,'').replace(/S\d{1,2}E\d{1,3}.*/i,'')
      .replace(/\b(1080p|720p|2160p|4K|WEB[- ]?DL|BluRay|x264|x265|HEVC|AAC|HDR)\b.*$/i,'')
      .replace(/[._]+/g,' ').trim().slice(0,60)||raw.slice(0,60);
    const q=encodeURIComponent(name);
    showToast('片名：'+name+(se?(' 第'+(+se[1])+'季第'+(+se[2])+'集'):'')+'\nASSRT搜字幕 / Bangumi搜番剧（点确定打开ASSRT）');
    if(confirm('打开ASSRT搜「'+name+'」字幕？取消则打开Bangumi搜番剧'))
      window.open('https://assrt.net/sub/?searchword='+q,'_blank');
    else window.open('https://bgm.tv/subject_search/'+q+'?cat=2','_blank');});
  // 台词灵感(一言/movie-quotes思路):随机一句+翻译,失败不挡
  tool('💬 台词灵感',async()=>{
    try{const j=await (await fetch('https://v1.hitokoto.cn/?c=i&c=k&encode=json')).json();
      const t=j.hitokoto||'';if(!t)throw new Error('empty');
      const o=cfg.target.startsWith('zh')?t:(await translateTexts([t],{source:'zh-CN'}))[0];
      showToast(t+(o!==t?'\n'+o:'')+(j.from?' ——《'+j.from+'》':''));}
    catch(e){showToast('台词接口暂时不可用');}});
  tool('🎤 语音输入',()=>{
    const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
    if(!SR){showToast('此浏览器不支持语音识别');return;}
    const r=new SR();r.lang=cfg.source==='auto'?'en-US':cfg.source;showToast('请说话…');
    r.onresult=async e=>{const t=e.results[0][0].transcript;const o=(await translateTexts([t]))[0];showToast(t+' → '+o);saveHist(t,o);speak(o,cfg.target);};
    r.onerror=e=>showToast('语音识别失败：'+e.error);r.start();});
  function speak(t,lang){try{const u=new SpeechSynthesisUtterance(t);u.lang=lang==='zh-CN'?'zh-CN':lang;speechSynthesis.speak(u);}catch(e){showToast('发音不可用');}}
  menu.querySelector('.xm-speak').onclick=()=>{const w=menu.querySelector('.xm-word').value.trim();if(w)speak(w,cfg.source==='auto'?'en':cfg.source);};
  menu.querySelector('.xm-dict').onclick=async()=>{
    const w=menu.querySelector('.xm-word').value.trim();if(!w)return;const out=menu.querySelector('.xm-dictout');out.textContent='查词中…';
    const tr=(await translateTexts([w]))[0];let def='';
    try{const j=await (await fetch('https://api.dictionaryapi.dev/api/v2/entries/en/'+encodeURIComponent(w))).json();
      def=j[0]?.meanings?.[0]?.definitions?.[0]?.definition||'';}catch(e){}
    out.textContent=w+' → '+tr+(def?'；'+def:'');saveHist(w,tr);};
  const glossEl=menu.querySelector('.xm-gloss');
  glossEl.value=Object.entries(JSON.parse(localStorage.getItem('xm-glossary')||'{}')).map(([a,b])=>a+'='+b).join('\n');
  glossEl.onchange=()=>{const g={};glossEl.value.split('\n').forEach(l=>{const[a,b]=l.split('=');if(a&&b)g[a.trim()]=b.trim();});
    localStorage.setItem('xm-glossary',JSON.stringify(g));showToast('术语表已保存 '+Object.keys(g).length+' 条');};
  menu.querySelector('.xm-offline').innerHTML='已缓存译文 '+Object.keys(cache).length+' 条、漫画 '+Object.keys(mangaCache).length+' 张；断网时已缓存内容可直接显示，新内容需联网。 <a href="#" class="xm-cclear">清缓存</a>';
  menu.querySelector('.xm-cclear').onclick=e=>{e.preventDefault();localStorage.removeItem('xm-tr-cache');localStorage.removeItem('xm-manga-cache');showToast('缓存已清');};
  renderHist();window.__xmHist=saveHist;
  const epInput=menu.querySelector('.xm-custom-ep');
  epInput.value=localStorage.getItem('xm-custom-ep')||'';
  menu.querySelector('.xm-ep-save').onclick=()=>{
    const raw=epInput.value.trim();
    if(raw&&!parseEps(raw).length){showToast('后端地址不对:需https://开头，多个用 | 分割');return;}
    if(raw)localStorage.setItem('xm-custom-ep',raw);else localStorage.removeItem('xm-custom-ep');
    showToast(raw?('自定义后端已保存 '+parseEps(raw).length+' 个，刷新页面生效'):'已恢复默认三载体，刷新页面生效');};

  const statusEl = menu.querySelector('.xm-status');
  const epLabel=u=>{try{const h=new URL(u).hostname;
    return h.includes('vercel')?'Vercel':h.includes('railway')?'Railway':h.includes('onrender')?'Render':h;}catch(e){return u;}};
  async function refreshStatus() {
    statusEl.innerHTML = ENDPOINTS.map(u=>'<span class="xm-dot"></span>'+epLabel(u)+' 检测中…').join('<br>');
    const ok = await Promise.all(ENDPOINTS.map((_,i)=>health(i,true)));
    statusEl.innerHTML = ENDPOINTS.map((u,i)=>
      '<span class="xm-dot ' + (ok[i] ? 'ok' : 'bad') + '"></span>'+epLabel(u)+' ' +
      (ok[i] ? '正常 '+Math.round(epMs[i])+'ms' : '不可用') + (epIdx === i && ok[i] ? ' · 使用中' : '')
    ).join('<br>') + (!ok.some(Boolean) ? '<br>载体全挂，谷歌直连兜底' : '');
    menu.querySelector('.xm-state').textContent=ok.some(Boolean)?'已连接':'谷歌兜底';
  }
  menu.querySelector('.xm-srcin').textContent = location.href;
  document.body.appendChild(menu);
  const fab = document.createElement('button'); fab.id = 'xm-fab'; fab.className = 'xm-glass'; fab.textContent = '译'; const badge=document.createElement('span');badge.id='xm-badge';badge.style.cssText='position:absolute;top:-4px;right:-4px;min-width:20px;height:20px;border-radius:999px;background:#ff2e88;color:#fff;font-size:11px;font-weight:800;display:none;align-items:center;justify-content:center;padding:0 5px;box-shadow:0 2px 8px rgba(0,0,0,.3)';fab.appendChild(badge);
  document.body.appendChild(fab);
  // 自由拖动：触摸/鼠标拖、松手吸附最近边缘、记住位置、拖动与点击区分、胶囊跟随
  const FAB = 52, EDGE = 12;
  const viewW=()=>window.visualViewport?window.visualViewport.width:innerWidth;
  const viewH=()=>window.visualViewport?window.visualViewport.height:innerHeight;
  function placeMenu() { // 胶囊跟随悬浮钮：在钮上方或下方、靠左或靠右自动选不溢出方向
    const r = fab.getBoundingClientRect();
    const above = r.top > viewH() / 2;
    menu.style.alignItems = r.left > viewW() / 2 ? 'flex-end' : 'flex-start';
    menu.style.left = menu.style.right = menu.style.top = menu.style.bottom = 'auto';
    if (r.left > viewW() / 2) menu.style.right = Math.max(10, viewW() - r.right) + 'px';
    else menu.style.left = Math.max(10, r.left) + 'px';
    if (above) menu.style.bottom = Math.max(10, viewH() - r.top + 10) + 'px';
    else menu.style.top = (r.bottom + 10) + 'px';
  }
  function clampFab(x, y) {
    return [Math.min(Math.max(x, EDGE), viewW() - FAB - EDGE),
            Math.min(Math.max(y, EDGE), viewH() - FAB - EDGE)];
  }
  function setFab(x, y, save) {
    const [cx, cy] = clampFab(x, y);
    fab.style.left = cx + 'px'; fab.style.top = cy + 'px';
    placeMenu();
    if (save) { try { localStorage.setItem('xm-fab-pos', JSON.stringify({ x: cx / viewW(), y: cy / viewH() })); } catch (e) {} }
  }
  try { const p = JSON.parse(localStorage.getItem('xm-fab-pos') || 'null');
    if (p) setFab(p.x * viewW(), p.y * viewH()); else setFab(viewW()-FAB-EDGE,viewH()-FAB-96);
  } catch (e) { placeMenu(); }
  addEventListener('resize', () => { const r = fab.getBoundingClientRect(); setFab(r.left, r.top); }, {passive:true});
  if(window.visualViewport)visualViewport.addEventListener('resize',()=>{const r=fab.getBoundingClientRect();setFab(r.left,r.top);},{passive:true});
  let drag = null, suppressClick = false;
  fab.addEventListener('pointerdown', e => {
    const r = fab.getBoundingClientRect();
    drag = { id: e.pointerId, sx: e.clientX, sy: e.clientY, ox: r.left, oy: r.top, moved: false };
    try{fab.setPointerCapture(e.pointerId);}catch(_){}
  });
  fab.addEventListener('pointermove', e => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.sx, dy = e.clientY - drag.sy;
    if (!drag.moved && Math.hypot(dx, dy) < 8) return; // 8px内算点击不误触
    if (!drag.moved) { drag.moved = true; fab.classList.add('dragging'); menu.classList.remove('open'); fab.classList.remove('open'); }
    e.preventDefault();
    setFab(drag.ox + dx, drag.oy + dy);
  });
  function endDrag(e) {
    if (!drag || e.pointerId !== drag.id) return;
    const wasDrag = drag.moved; drag = null;
    fab.classList.remove('dragging');
    if (wasDrag) { // 松手吸附最近左右边缘并记住
      const r = fab.getBoundingClientRect();
      setFab(r.left + FAB / 2 < viewW() / 2 ? EDGE : viewW() - FAB - EDGE, r.top, true);
      suppressClick = true; setTimeout(() => suppressClick = false, 350);
    }
  }
  fab.addEventListener('pointerup', endDrag);
  fab.addEventListener('pointercancel', endDrag);
  fab.onclick = () => { if (suppressClick) return; placeMenu(); menu.classList.toggle('open'); fab.classList.toggle('open'); if (menu.classList.contains('open')) { refreshStatus(); renderMangaDiag(); } };
  if (!enabled()) fab.style.opacity='.45';
  // 快捷键(外接键盘/iPad):Alt+T翻译整页+漫画,Alt+H切换原文/译文;输入框里打字不触发
  document.addEventListener('keydown',async ev=>{
    if(!ev.altKey||ev.metaKey||ev.ctrlKey)return;
    const tag=(ev.target&&ev.target.tagName)||'';
    const k=(ev.key||'').toLowerCase();
    if(k==='i'&&cfg.inputTr){ev.preventDefault();translateInputEl(ev.target);return;}
    if(/INPUT|TEXTAREA|SELECT/.test(tag)||ev.target.isContentEditable)return;
    if(k==='a'){ev.preventDefault();bigBtn.click();return;}
    if(k==='t'){ev.preventDefault();
      if(!enabled()){showToast('本站翻译已关闭');return;}
      mangaMode=true;watchImgs();collectChapter();
      const cnt=await translateFeed(document.body);
      showToast('快捷键翻译:文本 '+cnt+' 处，漫画滑动加载');}
    else if(k==='h'){ev.preventDefault();
      if(!hasTranslated){showToast('还没有翻译内容');return;}
      showingOriginal=!showingOriginal;
      doneNodes.forEach(x=>{x.nodeValue=showingOriginal?origMap.get(x):transMap.get(x);});
      document.querySelectorAll('.xm-bubble').forEach(e=>e.style.display=showingOriginal?'none':'flex');document.querySelectorAll('.xm-dual').forEach(e=>e.style.display=showingOriginal?'none':'');
      if(window.__xmBig)window.__xmBig();}
  });
  // 划词自动翻译(借鉴思路自研):选中文字停顿即译,不用点按钮
  let selT=null,lastSel='';
  document.addEventListener('selectionchange',()=>{
    if(!cfg.selAuto||!enabled())return;
    clearTimeout(selT);
    selT=setTimeout(async()=>{
      const sel=getSelection();const t=String(sel).trim();
      if(t.length<2||t.length>600||t===lastSel)return;
      const anchor=sel.anchorNode&&sel.anchorNode.parentElement;
      if(!anchor||anchor.closest('#xm-menu,#xm-toast,#xm-fab,.xm-dual,input,textarea,[contenteditable]'))return;
      lastSel=t;
      const o=(await translateTexts([t]))[0];
      if(o&&o!==t){showToast(o);if(window.__xmHist)window.__xmHist(t,o);}
    },550);});
  // 输入框翻译(借鉴思路自研):结尾打///或三空格触发,中文->英文/外文->目标语;Alt+I译整个输入框
  let inputBusy=false;
  async function translateInputEl(el){
    if(!el||inputBusy)return;
    const isCE=el.isContentEditable;
    if(!isCE&&!/INPUT|TEXTAREA/.test(el.tagName||''))return;
    let v=isCE?el.innerText:el.value;
    v=String(v||'').replace(/(\/{3}|\s{3})$/,'').trim();
    if(v.length<2)return;
    inputBusy=true;
    try{
      const zh=(v.match(/[\u4e00-\u9fff]/g)||[]).length;
      const tgt=zh>v.length*0.2?'en':cfg.target;
      const o=(await translateTexts([v],{source:'auto',target:tgt}))[0];
      if(o&&o!==v){
        if(isCE)el.innerText=o;else el.value=o;
        el.dispatchEvent(new Event('input',{bubbles:true}));
        showToast('输入框已译为'+(tgt==='en'?'英文':'目标语言'));
      }
    }catch(e){showToast('输入框翻译失败：'+e.message);}
    inputBusy=false;
  }
  document.addEventListener('input',e=>{
    if(!cfg.inputTr||inputBusy)return;
    const el=e.target;if(!el)return;
    const v=el.isContentEditable?el.innerText:el.value;
    if(typeof v==='string'&&/(\/{3}|\s{3})$/.test(v)&&v.trim().length>3)translateInputEl(el);
  },true);
  // 长按段落翻译(iOS代替鼠标悬停):按住段落0.65秒,只译这一段成双语块
  let lpT=null,lpXY=null;
  document.addEventListener('pointerdown',e=>{
    if(!cfg.longPress||!enabled())return;
    const t=e.target;
    if(!t||!t.closest||t.closest('#xm-menu,#xm-toast,#xm-fab,a,button,input,textarea,select,[contenteditable],img,video'))return;
    const block=t.closest('p,li,h1,h2,h3,h4,h5,h6,blockquote,figcaption,td,th');
    if(!block)return;
    lpXY=[e.clientX,e.clientY];
    clearTimeout(lpT);
    lpT=setTimeout(async()=>{
      const txt=(block.innerText||'').trim();
      if(txt.length<4||txt.length>1500)return;
      const o=(await translateTexts([txt]))[0];
      if(o&&o!==txt){
        let dual=block.nextElementSibling;
        if(!dual||!dual.classList.contains('xm-dual')){
          dual=document.createElement('div');block.after(dual);}
        dual.className='xm-dual xm-dual-'+cfg.dualTheme;dual.textContent=o;dual.style.display='';
        try{getSelection().removeAllRanges();}catch(_){}
        showToast('段落已译');
      }
    },650);
  },true);
  document.addEventListener('pointermove',e=>{
    if(lpXY&&Math.hypot(e.clientX-lpXY[0],e.clientY-lpXY[1])>10){clearTimeout(lpT);lpXY=null;}
  },true);
  ['pointerup','pointercancel'].forEach(ev=>document.addEventListener(ev,()=>{clearTimeout(lpT);lpXY=null;},true));
  mo.observe(document.body, { childList: true, subtree: true }); // 监听新内容，自动开才跟译
  if(cfg.adblock)setTimeout(()=>hideAds(document),300); // 进页先清广告
  killMetaRefresh();
  if (cfg.auto && enabled()) { translateFeed(document.body); watchImgs(); } // 打开页面按配置自动译
})();
