/* 한국어 이해 모듈 (브라우저 안에서 동작, 인터넷·API 키 불필요)
 *  NLU.analyze(text, ctx) → { intent, ents, text, fixes, ... }
 *    intent: "design" 설계 요청 | "make" 소재를 만들어 달라 | "info" 정보·설명 질문 | "made" 만드는 법 질문
 *            "compare" 둘 이상 비교 | "term" 용어 뜻 | "element" 원소 설명 | "faq" 도움말에서 찾은 답 | "chat" 인사·잡담 | "unknown"
 *  하는 일
 *   1) 조사 떼기: "다이아몬드를/다이아몬드의/다이아몬드랑" → 다이아몬드
 *   2) 오타·띄어쓰기에 너그러운 이름 찾기: 한글을 자모로 풀어 편집 거리로 비교 ("다이야몬드", "티타니움", "스뎅")
 *   3) 의도 판단: "만들어줘/만들어 가/만들고 싶어"(만들기), "알려줘/뭐야/어때/정보"(정보), "어떻게 만들어"(만드는 법), "비교/뭐가 더"(비교)
 *   4) 문맥: "그거", "이거", "방금 거"는 직전에 말한 소재를 가리킴
 */
(function () {
  "use strict";
  const E = window.Engine, D = E.data;

  // ---------------------------------------------------------------- 한글 자모 분해 · 편집 거리
  const CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ", JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ", JONG = " ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ";
  function jamo(s) {
    let out = "";
    for (const ch of s) {
      const c = ch.charCodeAt(0) - 0xac00;
      if (c >= 0 && c < 11172) out += CHO[Math.floor(c / 588)] + JUNG[Math.floor((c % 588) / 28)] + (c % 28 ? JONG[c % 28] : "");
      else out += ch;
    }
    return out;
  }
  function lev(a, b) {
    if (a === b) return 0;
    const m = a.length, n = b.length; if (!m || !n) return m || n;
    let prev = Array.from({ length: n + 1 }, (_, j) => j), cur = new Array(n + 1);
    for (let i = 1; i <= m; i++) {
      cur[0] = i;
      for (let j = 1; j <= n; j++) cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
      [prev, cur] = [cur, prev];
    }
    return prev[n];
  }
  const sim = (a, b) => { const x = jamo(a), y = jamo(b); return 1 - lev(x, y) / Math.max(x.length, y.length); };

  // ---------------------------------------------------------------- 조사·어미 떼기
  const JOSA = /(으로서|으로써|에서는|에서|이랑|하고|처럼|보다|같은|같이|만큼|정도|으로|에게|한테|이란|이라는|라는|이라고|라고|이요|은|는|이|가|을|를|의|로|와|과|랑|도|만|에|란|요)$/;
  function stem(tok) {
    let t = tok;
    for (let i = 0; i < 2; i++) { const s = t.replace(JOSA, ""); if (s === t || s.length < 1) break; t = s; }
    return t;
  }
  const escRe = k => k.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

  // ---------------------------------------------------------------- 사전 (소재·강종·원소·용어)
  const EL_KO = { C: ["탄소", "카본"], Si: ["규소", "실리콘"], Mn: ["망간"], Ni: ["니켈"], Cr: ["크롬", "크로뮴"], Mo: ["몰리브덴", "몰리브데넘", "몰리"],
    V: ["바나듐"], Cu: ["구리"], B: ["붕소", "보론"], Co: ["코발트"], W: ["텅스텐"], Nb: ["나이오븀", "니오븀"], Ti: ["타이타늄", "티타늄"], Al: ["알루미늄"] };
  const SLANG = { "스뎅": "스테인리스", "스텐레스": "스테인리스", "스테인레스": "스테인리스", "다이아": "다이아몬드", "티탄": "티타늄", "알미늄": "알루미늄", "알루미니움": "알루미늄",
    "두랄": "두랄루민", "신주": "황동", "놋": "황동", "무쇠": "회주철", "카바이드": "초경", "텅스텐카바이드": "초경" };
  const LEX = [];
  const add = (key, ent) => { const k = key.toLowerCase().trim(); if (k) LEX.push({ k, ...ent }); };
  D.refMetals.forEach((m, i) => { const e = { type: "material", id: i, name: m.name }; m.keys.forEach(k => add(k, e)); const n = m.name.split(" (")[0]; add(n, e);
    add(n.replace(/-[a-z]\d+$/i, ""), e); add(n.split(" ").slice(0, 2).join(" ").replace(/-[a-z]\d+$/i, ""), e); });   // "알루미늄 7075"처럼 이름 앞부분도
  const GRADE_ALIAS = { scm440: "4140", scm435: "4135", scm420: "4118", scm415: "4115", snc415: "3415", sncm439: "4340", sncm420: "8620", sk5: "1080", sk85: "1080", sm45c: "1045", sm55c: "1055", sm25c: "1025", sm20c: "1020", sm15c: "1015", sm10c: "1010", scr440: "5140", scr420: "5120", scr415: "5115", sup9: "5155", sup10: "6150", sup6: "9260" };
  const SUS = { sus304: "304 스테인리스", sus316: "316L", sus316l: "316L", sus430: "스테인리스", sus630: "17-4PH", s17400: "17-4PH" };
  D.presets.forEach((p, i) => { const e = { type: "steel", id: i, name: p.name }; add(p.name.split(" ")[0], e); add(p.name, e); });
  for (const [al, g] of Object.entries(GRADE_ALIAS)) { const i = D.presets.findIndex(p => p.name.split(" ")[0] === g); if (i >= 0) add(al, { type: "steel", id: i, name: D.presets[i].name }); }
  for (const [al, g] of Object.entries(SUS)) { const i = D.refMetals.findIndex(m => m.name.startsWith(g)); if (i >= 0) add(al, { type: "material", id: i, name: D.refMetals[i].name }); }
  for (const [term, [aliases]] of Object.entries(D.glossary || {})) { const e = { type: "term", id: term, name: term }; add(term, e); aliases.forEach(a => add(a, e)); }
  // 원소는 '정보' 질문에서만 쓰고, 금속 이름(구리·티타늄·텅스텐·알루미늄 등)은 소재가 먼저
  const ELEX = [];
  for (const [e, names] of Object.entries(EL_KO)) for (const n of [e, ...names]) ELEX.push({ k: n.toLowerCase(), type: "element", id: e, name: `${names[0]}(${e})` });
  const isShort = k => k.length <= 1 || (/^[a-z0-9.\-]+$/.test(k) && k.length <= 2);
  const isNumKey = k => /\d/.test(k) && /^[\d.\-a-z]+$/.test(k);

  // ---------------------------------------------------------------- 배운 말 (이 브라우저에만 저장)
  const LEARN_KEY = "alloyNluLearned";
  function learned() { try { return JSON.parse(localStorage.getItem(LEARN_KEY) || "{}"); } catch (e) { return {}; } }
  function saveLearned(o) { try { localStorage.setItem(LEARN_KEY, JSON.stringify(o)); } catch (e) { /* 저장 못 해도 이번 방문에서는 동작 */ } }
  function applyLearned(word, key) {
    const L = LEX.find(x => x.k === key && !x.learned); if (!L) return false;
    add(word, { type: L.type, id: L.id, name: L.name, learned: true }); return true;
  }
  function learn(word, key) {
    word = String(word).toLowerCase().trim(); if (word.length < 2 || word.length > 20) return false;
    if (!applyLearned(word, key)) return false;
    const o = learned(); o[word] = key; saveLearned(o); return true;
  }
  function forget() { saveLearned({}); for (let i = LEX.length - 1; i >= 0; i--) if (LEX[i].learned) LEX.splice(i, 1); }
  const learnedCount = () => LEX.filter(x => x.learned).length;
  const learnedList = () => Object.entries(learned());
  for (const [w, k] of learnedList()) applyLearned(w, k);

  function findEntities(low) {
    const found = [], used = [];
    const take = (ent, at, len, raw, fixed) => {
      if (used.some(([a, b]) => at < b && at + len > a)) return;
      if (found.some(f => f.type === ent.type && f.id === ent.id)) { used.push([at, at + len]); return; }
      used.push([at, at + len]); found.push({ ...ent, at, raw, fixed });
    };
    // ① 정확히 일치 (긴 이름부터)
    const lex = [...LEX].sort((a, b) => b.k.length - a.k.length);
    for (const L of lex) {
      if (isShort(L.k)) continue;
      const re = new RegExp((isNumKey(L.k) ? "(?<!(?:항복|인장|연신|강도|경도|hrc|hv|지름|직경|두께|온도|원료비)[^0-9]{0,5})" : "") + "(?<![0-9a-z가-힣])" + escRe(L.k) + (isNumKey(L.k) ? "(?![0-9])(?!\\s*(?:mpa|%|°|도|이상|이하|넘|미만|mm|시간|달러|usd))" : ""), "gi");
      let m; while ((m = re.exec(low))) take(L, m.index, L.k.length, m[0], null);
    }
    // ② 낱말 단위: 조사를 떼고 정확히 일치하거나, 은어·오타면 가장 비슷한 이름으로
    const toks = [...low.matchAll(/[0-9a-z가-힣.\-]+/g)];
    for (const tm of toks) {
      const raw = tm[0], st = stem(raw), at = tm.index;
      if (used.some(([a, b]) => at < b && at + raw.length > a)) continue;
      const slang = SLANG[st] || SLANG[raw];
      const target = slang || st;
      let best = null;
      for (const L of LEX) {
        if (isNumKey(L.k)) continue;   // 숫자 이름(4140 등)은 ①에서만 ("항복 1050" 같은 수치와 헷갈리지 않게)
        if (L.k === target) { best = { L, s: 1 }; break; }
        if (L.type === "term" || L.k.length < 3 || target.length < 2 || /^[a-z]/.test(L.k) !== /^[a-z]/.test(target)) continue;
        const s = sim(target, L.k);
        const need = target.length >= 3 && L.k.length >= 3 && target[0] === L.k[0] && target[1] === L.k[1] ? 0.66 : 0.78;   // 앞 두 글자가 같으면 더 너그럽게 (티타니움 → 티타늄)
        if (s >= need && (!best || s > best.s)) best = { L, s };
      }
      if (best) take(best.L, at, st.length, st, best.s < 1 || slang ? best.L.k : null);
    }
    return found.sort((a, b) => a.at - b.at);
  }
  function findElements(low) {
    const out = [];
    for (const L of ELEX) {
      const re = L.k.length <= 2 && /^[a-z]/.test(L.k) ? new RegExp("(?<![a-z])" + escRe(L.k) + "(?![a-z])", "i") : new RegExp("(?<![가-힣])" + escRe(L.k));
      if (re.test(low) && !out.some(o => o.id === L.id)) out.push(L);
    }
    return out;
  }
  // 오타 고친 결과를 보여 주기 위한 "혹시 ~?" 후보
  function didYouMean(low) {
    let best = null;
    for (const tm of low.matchAll(/[가-힣a-z]{2,}/g)) {
      const st = stem(tm[0]); if (st.length < 2) continue;
      for (const L of LEX) { if (L.k.length < 2 || isNumKey(L.k)) continue; const s = sim(st, L.k); if (s >= 0.55 && s < 1 && (!best || s > best.s)) best = { s, name: L.name, k: L.k, word: st }; }
    }
    return best;
  }

  // ---------------------------------------------------------------- 도움말 검색 (글자 두 개 묶음 유사도)
  // 낱말마다 조사를 떼고 글자 두 개 묶음으로 쪼갬 (낱말 사이는 잇지 않음)
  const bigrams = s => {
    const out = new Set();
    for (const w of s.toLowerCase().match(/[0-9a-z가-힣]+/g) || []) { const t = stem(w); for (let i = 0; i < t.length - 1; i++) out.add(t.slice(i, i + 2)); }
    return out;
  };
  const STOP = new Set(["뭐야", "알려", "려줘", "어떻", "떻게", "하나", "나요", "해요", "까요", "인가", "가요"]);
  function faqSearch(low) {
    const q = [...bigrams(low)].filter(b => !STOP.has(b)); if (q.length < 2) return null;
    let best = null;
    for (const [question, answer] of D.help.faq) {
      const qb = bigrams(question.toLowerCase()), ab = bigrams(answer.toLowerCase());
      const s = q.reduce((a, b) => a + (qb.has(b) ? 1 : ab.has(b) ? 0.35 : 0), 0) / q.length;
      if (!best || s > best.s) best = { s, question, answer };
    }
    return best && best.s >= 0.3 ? best : null;
  }

  // ---------------------------------------------------------------- 의도
  const RX = {
    made: /어떻게 ?(만들|만드|생기|생겨|제조|합성|얻)|만드는 ?(법|방법|과정|원리|방식)|만들어지는|제조|합성 ?(법|방법|과정|원리)|제련|생산 ?(법|방법|과정)|공정|원리|(과정|방법|방식)(으로|이|은|을)? ?.{0,8}(만들|생기|얻)|어디서 ?(나|생|캐)|원료/,
    make: /만들|만드|맨들|만둘|만듬|만듦|만즐|설계|제작|디자인|합성해|추천|찾아|구해|원해|필요해|필요한|갖고 ?싶|가지고 ?싶|얻고 ?싶|짜 ?줘|조합|레시피|뽑아/,
    info: /이야기|얘기|대해|대하여|역할|하는 ?일|효과|영향|왜|넣으면|넣는 ?이유|알려|알려줘|뭐야|뭐예요|뭐에요|뭔가요|뭔데|뭐지|뭐임|뭐냐|무엇|뭘까|설명|정보|특징|특성|성질|소개|궁금|어때|어떤 ?(거|것|금속|재료|소재)|이란|이라는 ?게|란 ?뭐|얼마나|몇 ?mpa|강도는|경도는|무게는|밀도는|장점|단점|용도|어디에 ?(써|쓰|사용)|쓰여|쓰이|가르쳐|말해 ?줘|얘기해|뭐에 ?좋|좋은 ?점|\?$/,
    compare: /비교|차이|다른 ?점|달라|다르|vs|versus|대결|누가 ?더|뭐가 ?더|무엇이 ?더|어느 ?(게|것이|쪽이?|거)|어떤 ?게 ?더|중에서?\s*(뭐|어느|누가|더)|더 ?(세|강|단단|가볍|무거|비싸|싸)[다냐니요?]|이길|맞붙/,
    greet: /^(안녕|하이|hi\b|hello|헬로|반가|ㅎㅇ|안뇽|하잉|좋은 ?(아침|저녁))/,
    thanks: /고마|감사|땡큐|thank|ㄱㅅ|ㄳ|최고야|잘했/,
    who: /넌 ?누구|너는 ?누구|누구(야|세요|니)|너 ?뭐야|이름이 ?뭐|정체|너는 ?뭐|ai야|챗봇/,
    help: /뭐부터|처음 ?(왔|써|이|인데)|시작 ?(하|해|방법)|뭘 ?할 ?줄|뭐 ?할 ?줄|할 ?줄 ?(아|알)|무슨 ?기능|뭘 ?(물어|해야)|뭐 ?(물어|해야)|뭐라고 ?(물어|해)|질문 ?(예시|추천)|예시 ?(보여|알려|좀)|뭐 ?(할 ?수|해 ?줄 ?수)|뭘 ?(할 ?수|해 ?줄)|무엇을 ?할|사용법|어떻게 ?(써|쓰는|사용|물어)|도와 ?줘|도움|help|기능/,
    pronoun: /그거|그건|그것|이거|이건|이것|저거|저건|걔|얘|방금|아까|위에 ?(거|것)|그 ?(금속|소재|재료|강)/,
  };

  function analyze(text, ctx = {}) {
    const raw = text.trim(), low = " " + raw.toLowerCase().replace(/\s+/g, " ") + " ";
    let ents = findEntities(low);
    const els = findElements(low);
    const has = k => RX[k].test(low.trim());
    const usedCtx = !ents.length && has("pronoun") && ctx.last;
    if (usedCtx) ents = [ctx.last];
    const fixes = ents.filter(e => e.fixed).map(e => ({ from: e.raw, to: e.fixed }));
    // 오타를 고친 문장 (설계 해석기로 넘김)
    let fixedText = raw;
    for (const f of fixes) fixedText = fixedText.replace(new RegExp(escRe(f.from), "i"), f.to);
    if (usedCtx) fixedText = fixedText.replace(RX.pronoun, (ctx.last.k || ctx.last.name));
    const mats = ents.filter(e => e.type === "material" || e.type === "steel");
    // "그거랑 알루미늄 비교": 직전에 말한 소재를 비교 대상에 넣음
    if (has("compare") && has("pronoun") && ctx.last && (ctx.last.type === "material" || ctx.last.type === "steel") && mats.length === 1 && !(mats[0].type === ctx.last.type && mats[0].id === ctx.last.id)) {
      mats.unshift(ctx.last); ents.unshift(ctx.last);
    }
    let terms = ents.filter(e => e.type === "term");
    const GENERIC = ["강철", "합금", "스테인리스"];
    if (els.length || mats.length) terms = terms.filter(t => !GENERIC.includes(t.id));
    // "주철이랑 강철이 뭐가 달라": 강철은 일반 구조용강(SS400)과 같은 것으로 보고 비교
    const steelWord = ents.find(e => e.type === "term" && e.id === "강철");
    if (steelWord && mats.length === 1 && has("compare")) mats.push({ type: "material", id: D.refMetals.findIndex(m => m.name.startsWith("SS400")), name: "SS400·A36 일반 구조용강", raw: "강철" });
    const hasNumberGoal = /\d\s*(mpa|gpa|%|hrc|hv)|(항복|인장|연신|강도)\D{0,6}\d/.test(low);
    const base = { ents, els, fixes, text: fixedText, usedCtx: !!usedCtx };

    // 인사·잡담
    if (!mats.length && !terms.length && !hasNumberGoal) {
      if (has("greet") && raw.length <= 15) return { ...base, intent: "chat", kind: "greet" };
      if (has("thanks") && raw.length <= 20) return { ...base, intent: "chat", kind: "thanks" };
      if (has("who")) return { ...base, intent: "chat", kind: "who" };
      if (has("help") && !has("make")) return { ...base, intent: "chat", kind: "help" };
    }
    // 순위 질문: "금속 중에 제일 단단한 게 뭐야", "가장 가벼운 건?"
    const rk = /(제일|가장|세상에서|1등|최고|젤|짱)\s*(단단|딱딱|센|강한|강력|가벼|무거|질긴|잘 ?늘어)/.exec(low);
    if (rk && /뭐|무엇|뭘|어떤|누구|있|\?/.test(low) && !has("make") && !hasNumberGoal) return { ...base, intent: "rank", rank: /가벼/.test(rk[2]) ? "light" : /무거/.test(rk[2]) ? "heavy" : /질긴|늘어/.test(rk[2]) ? "elong" : /단단|딱딱/.test(rk[2]) ? "hv" : "uts" };
    // 원소를 넣으면: "구리를 강철에 넣으면 뭐가 좋아"
    if (els.length && /넣으|넣는|넣어|넣었|첨가|섞으|섞는|들어가면/.test(low) && !has("make") && !hasNumberGoal) return { ...base, intent: "element", el: els[0] };
    // 용어 둘 비교: "풀림이랑 불림 차이"
    if (terms.length >= 2 && !mats.length && (has("compare") || has("info"))) return { ...base, intent: "terms", ents: terms.slice(0, 3) };
    // 비교: 소재가 둘 이상 + 비교 말
    if (mats.length >= 2 && (has("compare") || (has("info") && !has("make")) || /(랑|와|과|하고|vs)\s*\S+\s*$/.test(low.trim()))) return { ...base, intent: "compare", ents: mats.slice(0, 4) };
    if (mats.length === 1 && has("compare") && !has("made")) return { ...base, intent: "info", ent: mats[0], askVs: true };
    // 만드는 법
    if (mats.length && has("made")) return { ...base, intent: "made", ent: mats[0] };
    const compQ = /(뭘|뭐|무엇)(로|으로) ?(만들어|이루|구성)|성분이 ?(뭐|뭔|무엇)|구성 ?(성분|원소)/.test(low);   // "뭘로 만들어졌어" = 성분 질문
    if (mats.length && compQ) return { ...base, intent: "info", ent: mats[0] };
    const wishMat =/있어|있나|있을까|없어|없나|없을까|구할 ?수/.test(low) && !/알려|뭐야|뭐예요|뭔가요|설명|정보|특징|소개|궁금/.test(low) && /(강철|금속|철|강|재료|소재)/.test(low);
    const likeWord = /(처럼|같은|같이|만큼|급의?|수준|정도의?|버금|못지)/.test(low), wishWord = /없을까|없나|없어|있을까|있나|있어|구할 ?수|구하고|찾고|원해|갖고|가지고/.test(low);
    // 정보 질문
    if (mats.length && has("info") && !has("make") && !wishMat && !(likeWord && wishWord) && !hasNumberGoal) return { ...base, intent: "info", ent: mats[0] };
    // 만들어 달라
    if (mats.length && (has("make") || wishMat || (likeWord && wishWord) || /(급|수준|만큼|처럼|같은|정도의?)\s*(금속|강|강철|재료|소재|거|것)?/.test(low))) {
      return { ...base, intent: "make", ent: mats.find(m => m.type === "material") || mats[0] };
    }
    // 용어·원소 뜻
    if (terms.length && (has("info") || raw.replace(/[?\s]/g, "").length <= terms[0].raw.length + 2) && !hasNumberGoal && !has("make")) { const f = faqSearch(low); return f && f.s >= (/어떻게|왜|골라|고르|언제|방법|순서|괜찮|믿/.test(low) ? 0.35 : raw.replace(/[?\s]/g, "").length <= terms[0].raw.length + 6 ? 1.1 : 0.8) ?{ ...base, intent: "faq", faq: f } : { ...base, intent: "term", ent: terms[0] }; }
    if (els.length && has("info") && !has("make") && !hasNumberGoal) return { ...base, intent: "element", el: els[0] };
    // 소재 이름만 덜렁 ("다이아몬드", "4140?")
    if (mats.length && raw.replace(/[?!.\s]/g, "").length <= (mats[0].raw || "").length + 3) return { ...base, intent: "info", ent: mats[0] };
    // 설계 해석기로 넘겨 보기 (숫자·용도·정도 표현 등)
    const spec = window.Designer.parse(fixedText, ctx.prev);
    if (!spec.empty) return { ...base, intent: "design", spec };
    // 도움말에서 찾기
    if (has("info") || has("made") || /왜|어떻게|무슨|뭐/.test(low)) {
      const f = faqSearch(low);
      if (f) return { ...base, intent: "faq", faq: f };
    }
    if (mats.length) return { ...base, intent: "info", ent: mats[0] };
    const g = didYouMean(low);
    return { ...base, intent: "unknown", guess: g && g.name, guessInfo: g, orig: raw, kind: has("make") ? "make" : null };
  }

  window.NLU = { analyze, sim, jamo, stem, findEntities, learn, forget, learnedList, learnedCount };
})();
