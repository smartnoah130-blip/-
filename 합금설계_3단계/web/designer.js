/* AI 설계 도우미: 말로 쓴 요청 → 조건 해석 → 강도 모델로 역탐색(유전 알고리즘) → 새 조성 후보 + 실존 강종 추천.
 *  Designer.parse(text, prev)  → { goals, exclude, bounds, prefer, ... , notes }
 *  Designer.search(spec, onProgress) → Promise<{ designs, steels }>
 * 모두 브라우저 안에서 계산합니다(인터넷·API 키 불필요).
 */
(function () {
  "use strict";
  const E = window.Engine, D = E.data, EL = E.ELEMENTS;
  const KO = { C: ["탄소", "카본"], Si: ["규소", "실리콘"], Mn: ["망간"], Ni: ["니켈"], Cr: ["크롬", "크로뮴"], Mo: ["몰리브덴", "몰리브데넘", "몰리"],
    V: ["바나듐"], Cu: ["구리"], B: ["붕소", "보론"], Co: ["코발트"], W: ["텅스텐"], Nb: ["나이오븀", "니오븀"], Ti: ["타이타늄", "티타늄"], Al: ["알루미늄"] };
  const TNAME = { YS: "항복강도", UTS: "인장강도", elong: "연신율" };
  const UNIT = { YS: "MPa", UTS: "MPa", elong: "%" };

  // 용도별 기준 (ISO 898-1 볼트 강도 등급은 규격 최소값, 나머지는 흔히 쓰는 대략값)
  const USES = [
    [/12\.9/, { YS: [1100], UTS: [1220], elong: [8] }, "볼트 12.9 등급(ISO 898-1 최소값)"],
    [/10\.9/, { YS: [940], UTS: [1040], elong: [9] }, "볼트 10.9 등급(ISO 898-1 최소값)"],
    [/8\.8/, { YS: [640], UTS: [800], elong: [12] }, "볼트 8.8 등급(ISO 898-1 최소값)"],
    [/볼트|나사|bolt/i, { YS: [940], UTS: [1040], elong: [9] }, "고강도 볼트(10.9 등급 수준)"],
    [/스프링|spring/i, { YS: [1200], elong: [8] }, "스프링(높은 탄성 한도, 대략값)"],
    [/칼|칼날|나이프|도검|knife|blade/i, { UTS: [1700] }, "칼날(높은 경도, 대략값)"],
    [/공구|tool|펀치|끌/i, { UTS: [1800] }, "공구(높은 경도, 대략값)"],
    [/기어|gear/i, { UTS: [1000], elong: [12] }, "기어 심부(대략값)"],
    [/축|샤프트|shaft|크랭크/i, { YS: [650], elong: [15] }, "축(강도와 인성 균형, 대략값)"],
    [/철근/, { YS: [400], elong: [14] }, "철근(SD400 수준)"],
    [/자동차 ?(차체|바디|외판)|차체|범퍼/, { YS: [300], elong: [24] }, "자동차 차체(성형이 쉬운 강)"],
    [/베어링|bearing/i, { UTS: [1900] }, "베어링(매우 높은 경도)"],
    [/와이어|케이블|로프|wire/i, { UTS: [1770], elong: [4] }, "와이어 로프(1,770 MPa 등급)"],
    [/레일|철도|선로/, { UTS: [880], elong: [10] }, "철도 레일(대략 880 MPa급)"],
    [/체인|사슬|chain/i, { YS: [800], elong: [12] }, "체인(대략값)"],
    [/망치|해머|hammer|렌치|스패너|wrench/i, { UTS: [1000], elong: [10] }, "망치·렌치류(대략값)"],
    [/못|핀|pin|리벳/i, { YS: [500], elong: [12] }, "못·핀(대략값)"],
    [/커넥팅 ?로드|크랭크 ?축|엔진 ?부품/, { YS: [800], elong: [12] }, "엔진 구동 부품(대략값)"],
    [/자전거|bike|bicycle/i, { YS: [600], elong: [15] }, "자전거 프레임용 강(대략값)"],
    [/드릴|톱날|줄칼|펀치|금형|다이스/, { UTS: [1900] }, "공구·금형(매우 높은 경도)"],
    [/방패|갑옷|방탄|armor/i, { YS: [1100], UTS: [1300], elong: [10] }, "보호용 강판(내마모강 수준, 방탄 성능 보장 아님)"],
    [/구조|프레임|건축|교량|빔|frame/i, { YS: [350], elong: [20] }, "구조용(용접 쉬운 강, 대략값)"],
  ];

  // 경도 환산(대략): HRC → HV (ASTM E140 표 근사), 인장강도 ≈ HV × 3.2
  const HRC_HV = [[20, 240], [25, 266], [30, 302], [35, 345], [40, 392], [45, 446], [50, 513], [55, 595], [60, 697], [65, 832]];
  function hrcToHv(h) {
    h = Math.min(Math.max(h, 20), 65);
    for (let i = 1; i < HRC_HV.length; i++) if (h <= HRC_HV[i][0]) { const [a, x] = HRC_HV[i - 1], [b, y] = HRC_HV[i]; return x + (y - x) * (h - a) / (b - a); }
    return 832;
  }
  // 이 도구가 다룰 수 있는 한계(학습 데이터 최고값 근처)
  const CEIL = { YS: 1600, UTS: 1900 };
  const esc_ = k => k.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

  // ---------------------------------------------------------------- 해석
  function num(s) { return parseFloat(String(s).replace(/,/g, "")); }
  function parse(text, prev) {
    const t = " " + text.replace(/\s+/g, " ").trim() + " ";
    const low = t.toLowerCase();
    const spec = { goals: {}, exclude: [], bounds: {}, prefer: null, maxCost: null, minCI: null, weld: false, cooling: null,
      temperOff: false, allowBrittle: false, size: null, temper_h: null, notes: [], understood: [] };
    const say = s => spec.understood.push(s);
    const setGoal = (k, op, v, why) => { spec.goals[k] = spec.goals[k] || {}; spec.goals[k][op] = v; if (why) say(why); };

    // 1) 명시적 수치 목표: "항복 800 이상", "인장강도 1000MPa 넘게", "연신율 15% 이상", "yield >= 800"
    const KEYS = [["YS", "(?:항복\\s*강도|항복|yield|ys)"], ["UTS", "(?:인장\\s*강도|인장|tensile|uts)"], ["elong", "(?:연신\\s*율|연신률|연신|elongation|elong)"]];
    const MIN = "(이상|넘게|넘는|넘을|초과|보다\\s*크|보다\\s*높|최소|at least|>=|>|이 넘)";
    const MAX = "(이하|미만|보다\\s*작|보다\\s*낮|최대|넘지|at most|<=|<)";
    for (const [k, kw] of KEYS) {
      const re = new RegExp(kw + "[^0-9가-힣a-z]{0,6}(?:가|이|은|는|을|를|:)?\\s*(최소|최대)?\\s*(\\d[\\d,]*\\.?\\d*)\\s*(mpa|gpa|기가|%|퍼센트|프로)?\\s*" + `(?:${MIN}|${MAX})?`, "gi");
      let m;
      while ((m = re.exec(t))) {
        let v = num(m[2]);
        if (/gpa|기가/i.test(m[3] || "") && k !== "elong") v *= 1000;
        const isMax = (m[1] === "최대") || (m[5] && !m[4]);
        setGoal(k, isMax ? "max" : "min", v);
      }
    }
    // 단위만 있는 수치: "800MPa 이상", "1GPa 이상" → 항복으로 본다
    if (!Object.keys(spec.goals).length) {
      const m = /(\d[\d,]*\.?\d*)\s*(mpa|gpa|기가)\s*(이상|넘|급|정도|짜리)?/i.exec(t);
      if (m) { const v = num(m[1]) * (/mpa/i.test(m[2]) ? 1 : 1000); setGoal("YS", "min", v); spec.notes.push(`"${m[0].trim()}"는 항복강도로 해석했습니다. 인장강도를 뜻했다면 "인장 ${v} 이상"처럼 써 주세요.`); }
    }
    // 그냥 "강도 900", "힘 1000 이상"
    if (!Object.keys(spec.goals).length) {
      const m = /(?:강도|세기|힘)[^0-9가-힣a-z]{0,6}(?:가|이|은|는|:)?\s*(\d[\d,]*\.?\d*)\s*(?:mpa)?\s*(이상|넘|초과|이하|미만)?/i.exec(t);
      if (m && num(m[1]) >= 100) setGoal("YS", /이하|미만/.test(m[2] || "") ? "max" : "min", num(m[1]), `강도 ${num(m[1])} → 항복강도 기준으로 해석(항복강도 ${/이하|미만/.test(m[2] || "") ? "≤" : "≥"} ${num(m[1])} MPa)`);
    }
    // 경도 HRC·HV·HB, kgf/mm² → 인장강도로 환산
    if (!spec.goals.UTS) {
      let hv = null, why = "";
      let m = /(?:hrc|로크웰\s*c?)\s*[:은는이가]?\s*(\d{2}(?:\.\d)?)/i.exec(t) || /(\d{2}(?:\.\d)?)\s*hrc/i.exec(t);
      if (m) { hv = hrcToHv(num(m[1])); why = `HRC ${num(m[1])}`; }
      else if ((m = /(?:hv|비커스|빅커스|hb|브리넬)\s*[:은는이가]?\s*(\d{2,4})/i.exec(t) || /(\d{2,4})\s*(?:hv|hb)\b/i.exec(t))) { hv = num(m[1]); why = `${/hb|브리넬/i.test(m[0]) ? "HB" : "HV"} ${hv}`; }
      if (hv) { const u = Math.round(hv * 3.2 / 10) * 10; setGoal("UTS", "min", u, `경도 ${why} → 인장강도 약 ${u} MPa로 환산 (HV×3.2 어림)`); }
      else if ((m = /(\d{2,3})\s*kg(?:f)?\s*\/?\s*(?:mm|㎟)/i.exec(t))) { const u = Math.round(num(m[1]) * 9.80665 / 10) * 10; setGoal("UTS", "min", u, `${m[1]} kgf/mm² → 약 ${u} MPa`); }
    }
    // 2) 유명 강종·금속·소재 비교: "4140보다 강한", "다이아몬드 정도의 강도", "티타늄만큼 튼튼한"
    const refs = [...D.presets.map(p => ({ name: p.name, keys: [p.name.split(" ")[0].toLowerCase()], ys: p.measured.YS, uts: p.measured.UTS, hv: null, steel: true })),
      ...D.refMetals.filter(m => m.YS || m.UTS).map(m => ({ name: m.name.replace(/ \(.*\)$/, ""), keys: m.keys, ys: m.YS, uts: m.UTS, hv: m.hv, note: m.note, steel: false }))];
    const CMP = "(?:은|는|이|가|의|랑|이랑|와|과|하고|도)?\\s*(정도(?:의|로)?|만큼|만한|같은|같이|처럼|급|수준|비슷|버금|못지|맞먹|닮은|보다|이상|넘는|넘게|능가|뛰어넘|짜리)";
    const hardWords = /경도|단단|딱딱|hardness|긁|스크래치/.test(low);
    for (const r of refs) {
      for (const k of r.keys) {
        const shortNum = /\d/.test(k) && /^[\d.\-a-z]+$/.test(k) && k.length <= 4;
        const m = new RegExp("(?<![0-9a-z가-힣])" + esc_(k) + CMP, "i").exec(low);
        if (!m) continue;
        const w = m[1];
        if (shortNum && /^(이상|넘는|넘게|능가|뛰어넘)/.test(w)) continue;
        const near = low.slice(m.index, m.index + 30);
        if (/^보다/.test(w) && /약|무르|낮|싸|가볍/.test(near) && !/강|단단|튼튼|세/.test(low.slice(m.index, m.index + 20))) {
          if (/싸/.test(near)) { spec.prefer = "cost"; say(`${r.name}보다 싸게 → 원료비 우선`); }
          continue;
        }
        const over = /^(보다|이상|넘|능가|뛰어넘)/.test(w), f = over ? 1.05 : 0.95;
        const useHv = hardWords && r.hv && !r.steel;
        const wantUTS = /인장/.test(low) || !r.ys || useHv, key = wantUTS ? "UTS" : "YS";
        const base = useHv ? r.hv * 3.2 : (wantUTS ? r.uts : r.ys);
        const goal = Math.round(base * f / 10) * 10;
        say(`${r.name}${over ? "보다 강하게" : " 수준으로"} → ${TNAME[key]} ≥ ${goal.toLocaleString()} MPa` + (useHv ? ` (경도 HV ${r.hv.toLocaleString()} ÷ 환산)` : ` (${r.name} 대표값 ${Math.round(base).toLocaleString()} MPa 기준)`));
        if (r.note) spec.notes.push(`${r.name}: ${r.note}`);
        setGoal(key, "min", goal);
      }
    }
    // 비교어 없이 소재 이름만 말해도 이해: "다이아몬드 같은 금속 만들어줘"
    if (!Object.keys(spec.goals).length) {
      for (const r of refs) {
        if (r.steel) continue;
        const hit = r.keys.find(k => k.length >= 2 && !(/\d/.test(k) && /^[\d.\-a-z]+$/.test(k) && k.length <= 4) && new RegExp("(?<![0-9a-z가-힣])" + esc_(k), "i").test(low));
        if (!hit) continue;
        const useHv = hardWords && r.hv, wantUTS = !r.ys || /인장/.test(low) || useHv, key = wantUTS ? "UTS" : "YS";
        const base = useHv ? r.hv * 3.2 : (wantUTS ? r.uts : r.ys), goal = Math.round(base * 0.95 / 10) * 10;
        say(`"${hit}" 언급 → ${r.name} 수준으로: ${TNAME[key]} ≥ ${goal.toLocaleString()} MPa`);
        if (r.note) spec.notes.push(`${r.name}: ${r.note}`);
        setGoal(key, "min", goal); break;
      }
    }
    // 3) 용도
    if (!Object.keys(spec.goals).length) {
      for (const [re, goals, label] of USES) if (re.test(t)) {
        for (const [k, [v]] of Object.entries(goals)) setGoal(k, "min", v);
        say(`용도 "${label}" → ` + Object.entries(goals).map(([k, [v]]) => `${TNAME[k]} ≥ ${v}${UNIT[k]}`).join(", "));
        break;
      }
    }
    // 3.5) 숫자 없는 말: "엄청 튼튼한", "아주 단단한", "세상에서 제일 센", "안 부러지는"
    if (!Object.keys(spec.goals).length) {
      const adj = /강한|강하|강력|강도|단단|딱딱|튼튼|힘센|힘이 ?(세|센|좋)|견고|세게|센 ?(금속|철|강)|안 ?(부러|휘|깨|찌그러)|굳건|탄탄|질긴|질기|세다|센\s*것/.test(low);
      if (adj) {
        const TOP = /최강|극강|끝판|무적|역대급|세상에서|세계에서|우주에서|제일|가장|최고|울트라|슈퍼|초강|초고|말도 ?안|미친|상상초월|뚫리지|뚫을 ?수 ?없|절대/;
        const VERY = /아주|매우|엄청|굉장|진짜|되게|무척|상당|너무|겁나|완전|많이|심하게|꽤/;
        const LITTLE = /약간|조금|살짝|적당|그럭저럭|어느 ?정도/;
        const top = TOP.test(low), very = VERY.test(low), little = LITTLE.test(low);
        const L = top ? [1500, "세상에서 가장 센 쪽(이 도구의 한계에 가까운 강도)"] : very ? [1000, "아주 높음(고강도 볼트급)"] : little ? [450, "조금 높음(일반 구조용보다 약간 위)"] : [700, "높음(기계 구조용 열처리강 수준)"];
        const word = (low.match(TOP) || low.match(VERY) || low.match(LITTLE) || ["보통"])[0];
        setGoal("YS", "min", L[0], `"${word}" 강한 → ${L[1]}: 항복강도 ≥ ${L[0]} MPa`);
        if (top) spec.prefer = "strength";
        if (/안 ?(부러|깨|휘)|질긴|질기/.test(low)) setGoal("elong", "min", very || top ? 15 : 12, "안 부러지는·질긴 → 연신율 확보");
        spec.notes.push("숫자 없이 말씀하셔서 강도 수준을 제가 짐작했습니다. 더 정확히 원하시면 \"항복 1000 이상\"처럼 숫자로, 또는 \"4140보다 강하게\"처럼 비교로 말해 주세요.");
      }
    }
    // 4) 원소 제외·범위
    const ALLN = Object.entries(KO).flatMap(([e, n]) => [e, ...n]).map(x => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
    for (const [e, names] of Object.entries(KO)) {
      const alts = [e, ...names].map(x => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
      // "니켈이랑 몰리브덴 없이"처럼 여러 원소를 이어 말해도 앞의 원소까지 뺌
      const ex = new RegExp(`(?:^|[^a-z가-힣])(?:${alts})(?:은|는|을|를|이|가)?(?:\\s*(?:이랑|랑|와|과|하고|,|·|및)\\s*(?:${ALLN})(?:은|는|을|를|이|가)?)*\\s*(?:빼고|빼서|빼|뺀|제외|없이|없는|안 ?넣|넣지 ?말|금지|쓰지 ?말|안 ?쓰|말고|안 ?들어(?:간|가|있)|들어가지 ?않|들어있지 ?않|포함하지 ?않|포함 ?안|배제|x\\b)`, "i");
      const ex2 = new RegExp(`(?:no|without|노)\\s*(?:${alts})(?![a-z])`, "i");
      if (ex.test(t) || ex2.test(t)) { if (!spec.exclude.includes(e)) spec.exclude.push(e); continue; }
      const bd = new RegExp(`(?:^|[^a-z가-힣])(?:${alts})\\s*(?:은|는|을|를|이|가)?\\s*(\\d*\\.?\\d+)\\s*%?\\s*(이하|미만|이상|넘게|까지|정도|쯤)`, "i");
      const m = bd.exec(t);
      if (m && EL.includes(e)) {
        const v = num(m[1]), [lo, hi] = E.bounds[e];
        if (/이하|미만|까지/.test(m[2])) spec.bounds[e] = [lo, Math.min(v, hi)];
        else if (/이상|넘게/.test(m[2])) spec.bounds[e] = [Math.max(v, lo), hi];
        else spec.bounds[e] = [Math.max(v * 0.85, lo), Math.min(v * 1.15, hi)];
      }
    }
    if (spec.exclude.length) say(`${spec.exclude.join(", ")} 빼기`);
    for (const [e, [a, b]] of Object.entries(spec.bounds)) say(`${e} ${+a.toFixed(3)} ~ ${+b.toFixed(3)}%`);
    // 5) 원가·내식·용접·인성
    let m = /(?:원료비|원가|가격|단가|비용)[^0-9]{0,8}(\d*\.?\d+)\s*(?:usd|달러|\$)?/i.exec(t);
    if (m) { spec.maxCost = num(m[1]); say(`원료비 ≤ ${spec.maxCost} USD/kg`); }
    if (/싸게|싼|저렴|값싼|가성비|원가 ?절감|cheap|저가|경제적/.test(low)) { spec.prefer = "cost"; say("원료비 우선"); }
    if (/녹|부식|내식|내후|corrosion|rust|해안|비 맞/.test(low)) {
      spec.minCI = 6; say("대기 부식 저항: 내후성 지수 ≥ 6 (ASTM G101, 내후성강 수준)");
      if (/바닷물|해수|산성|약품|스테인리스|stainless/.test(low)) spec.notes.push("바닷물·약품 같은 환경은 이 도구의 저합금강 범위를 벗어납니다. 이런 환경에는 스테인리스강(Cr 10.5% 이상)을 검토하세요.");
    }
    if (/용접|weld/.test(low)) { spec.weld = true; say("용접성: 탄소당량 CE ≤ 0.45"); }
    if (/질긴|질기|인성|충격|깨지지|안 ?깨|toughness|잘 ?늘어|연성/.test(low)) { if (!spec.prefer) spec.prefer = "ductility"; say("인성·연신 우선 (취성 열처리 피함)"); }
    if (/가장 ?강|최고 ?강|제일 ?강|최대한 ?강|strongest|최강|더 ?강하게|강하게/.test(low) && !Object.keys(spec.goals).length) { spec.prefer = "strength"; say("강도 최대 우선"); }
    if (/취성 ?허용|깨져도|단단하기만/.test(low)) spec.allowBrittle = true;
    // 6) 열처리
    if (/수냉|물에 ?담금|water/.test(low)) { spec.cooling = [3]; say("수냉 담금질"); }
    else if (/오일|기름|유냉|oil/.test(low)) { spec.cooling = [2]; say("오일 담금질"); }
    else if (/노멀라이징|공냉|normaliz/.test(low)) { spec.cooling = [1]; say("노멀라이징(공냉)"); }
    else if (/풀림|어닐|anneal|노냉/.test(low)) { spec.cooling = [0]; say("풀림(노냉)"); }
    else if (/담금질 ?(없이|안|하지)|열처리 ?(없이|안|하지)/.test(low)) { spec.cooling = [0, 1]; say("담금질 없이 (공냉·노냉)"); }
    if (/뜨임 ?(없이|안|하지)/.test(low)) { spec.temperOff = true; say("뜨임 없이"); }
    m = /(?:지름|직경|두께|단면|굵기)[^0-9]{0,6}(\d+\.?\d*)\s*mm/i.exec(t) || /(\d+\.?\d*)\s*mm\s*(?:봉|환봉|짜리|굵기|두께)/i.exec(t);
    if (m) { spec.size = Math.min(Math.max(num(m[1]), 5), 300); say(`단면 지름 ${spec.size} mm`); }
    m = /뜨임[^0-9]{0,8}(\d+\.?\d*)\s*시간/.exec(t);
    if (m) { spec.temper_h = num(m[1]); say(`뜨임 ${spec.temper_h}시간`); }
    // 7) 후속 질문: 목표가 없으면 직전 질문의 목표를 이어받고, "더 강하게/더 싸게"를 반영
    const own = spec.understood.length > 0 || spec.exclude.length > 0 || Object.keys(spec.bounds).length > 0 || /더 ?(강|튼튼|늘어|질기|싸|저렴)|강도 ?올|연신 ?올/.test(low);
    if (prev && own) {
      const follow = !Object.keys(spec.goals).length;
      if (follow) {
        spec.goals = JSON.parse(JSON.stringify(prev.goals));
        for (const k of ["exclude"]) spec[k] = [...new Set([...prev[k], ...spec[k]])];
        spec.bounds = { ...prev.bounds, ...spec.bounds };
        for (const k of ["maxCost", "minCI", "cooling", "size", "temper_h"]) if (spec[k] == null) spec[k] = prev[k];
        spec.weld = spec.weld || prev.weld; spec.temperOff = spec.temperOff || prev.temperOff;
        if (!spec.prefer) spec.prefer = prev.prefer;
        if (/더 ?강|더 ?튼튼|강도 ?올/.test(low)) { for (const k of ["YS", "UTS"]) if (spec.goals[k] && spec.goals[k].min) spec.goals[k].min = Math.round(spec.goals[k].min * 1.15); spec.prefer = "strength"; say("직전 조건에서 강도 목표 15% 올림"); }
        if (/더 ?늘어|더 ?질기|연신 ?올/.test(low)) { if (spec.goals.elong && spec.goals.elong.min) spec.goals.elong.min += 3; else spec.goals.elong = { min: 18 }; say("직전 조건에서 연신 목표 올림"); }
        if (spec.understood.length === 0 || Object.keys(prev.goals).length) say("나머지는 직전 질문 조건을 이어받음");
      }
    }
    for (const [k, g] of Object.entries(spec.goals)) for (const op of ["min", "max"]) if (g[op] != null && !spec.understood.some(u => u.includes(TNAME[k]))) say(`${TNAME[k]} ${op === "min" ? "≥" : "≤"} ${g[op]} ${UNIT[k]}`);
    // 이 도구의 한계를 넘는 목표는 한계 값으로 낮추고 이유를 솔직히 알려 줌
    let capped = false;
    for (const k of ["YS", "UTS"]) {
      const g = spec.goals[k];
      if (g && g.min > CEIL[k]) {
        spec.notes.push(`요청한 ${TNAME[k]} ${Math.round(g.min).toLocaleString()} MPa는 이 도구로 설계할 수 있는 강철의 한계를 넘습니다. 학습 데이터의 최고값은 항복 2,000 / 인장 2,310 MPa(뜨임 없는 공구강 몇 건)이고 모델 예측은 보통 항복 1,700 MPa 아래입니다. 그래서 목표를 ${TNAME[k]} ${CEIL[k].toLocaleString()} MPa로 낮춰 "만들 수 있는 가장 센" 설계를 찾았습니다. 그보다 강한 금속은 마레이징강(항복 약 2,000 MPa) 같은 고합금 초고강도강이 필요합니다.`);
        say(`목표를 ${TNAME[k]} ${CEIL[k].toLocaleString()} MPa(한계)로 조정`);
        capped = capped || { k, v: g.min, label: `${TNAME[k]} ${Math.round(g.min).toLocaleString()} MPa` }; g.min = CEIL[k];
      }
    }
    if (capped) { spec.prefer = "strength"; spec.capped = capped; }
    if (/가벼|경량|무게|light/.test(low)) spec.notes.push("강철은 알루미늄보다 약 2.9배, 티타늄보다 1.8배 무겁습니다. 가벼우면서 강해야 한다면 실험실의 '유명 금속과 비교 → 무게당 강도'를 확인하세요. 같은 무게 기준으로는 티타늄·알루미늄 7075가 유리한 경우가 많습니다.");
    if (/경도|hrc|hv|브리넬|로크웰/.test(low) && !spec.goals.UTS) spec.notes.push("경도는 직접 예측하지 않고 인장강도로 어림합니다(HV ≈ 인장강도 MPa ÷ 3.2). \"HRC 55 이상\"처럼 숫자를 쓰면 자동으로 환산합니다.");
    if (/알루미늄|티타늄|구리|마그네슘|스테인리스|인코넬|황동/.test(low) && /만들|설계|조성/.test(low) && !spec.understood.some(u => u.includes("대표값")))
      spec.notes.push("이 도구가 설계하는 것은 저합금강·탄소강입니다. 다른 금속은 아래 '유명 금속과 비교'에서 대표값으로만 비교합니다.");
    spec.empty = !Object.keys(spec.goals).length && !spec.prefer && !spec.exclude.length && spec.maxCost == null && spec.minCI == null && !spec.weld;
    if (!spec.prefer) spec.prefer = "balanced";
    return spec;
  }

  // ---------------------------------------------------------------- 점수
  const Phi = x => 0.5 * (1 + erf(x / Math.SQRT2));
  function erf(x) { const s = Math.sign(x); x = Math.abs(x); const t = 1 / (1 + 0.3275911 * x);
    return s * (1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-x * x)); }
  const DOMAIN_W = { "안쪽": 1, "경계": 0.6, "바깥": 0.12 };
  function score(spec, comp, proc) {
    const q = E.quick(comp, proc);
    let p = 1;
    for (const [k, g] of Object.entries(spec.goals)) {
      const m = q[k].mean, sd = Math.max((q[k].hi - q[k].lo) / (2 * 1.645), 1e-6);
      if (g.min != null) p *= Phi((m - g.min) / sd);
      if (g.max != null) p *= Phi((g.max - m) / sd);
    }
    let w = DOMAIN_W[q.level];
    if (q.YS.mean > q.UTS.mean) w *= 0.2;
    if (q.tough.length && !spec.allowBrittle) w *= 0.25;
    if (spec.weld && q.ce > 0.45) w *= Math.exp(-(q.ce - 0.45) / 0.05);
    if (spec.maxCost != null && q.cost > spec.maxCost) w *= 0.01;
    if (spec.minCI != null && q.ci < spec.minCI) w *= 0.02 * Math.exp(-(spec.minCI - q.ci));
    let pref = 1;
    if (spec.prefer === "cost") pref = Math.exp(-(q.cost - 0.5) / 0.4);
    else if (spec.prefer === "strength") pref = Math.pow(q.YS.mean / 1000, 2);
    else if (spec.prefer === "ductility") pref = 1 + q.elong.mean / 15;
    else { // balanced: 목표보다 20% 넘게 강하면 감점, 연신은 약간 우대
      for (const k of ["YS", "UTS"]) { const g = spec.goals[k]; if (g && g.min) { const r = q[k].mean / g.min; if (r > 1.2) pref *= Math.exp(-(r - 1.2) / 0.2); } }
      pref *= 1 + q.elong.mean / 60;
      pref *= Math.exp(-(q.cost - 0.6) / 2);
    }
    return { s: p * w * pref, p, q };
  }

  // ---------------------------------------------------------------- 탐색
  function procSpace(spec) {
    const coolings = spec.cooling || [2, 3];
    return { coolings, temperOff: spec.temperOff, size: spec.size || 25, temper_h: spec.temper_h || 1 };
  }
  function elBounds(spec) {
    const b = {};
    for (const e of EL) b[e] = spec.exclude.includes(e) ? [0, 0] : (spec.bounds[e] || E.bounds[e]);
    return b;
  }
  const rnd = (a, b) => a + Math.random() * (b - a);
  const pick = arr => arr[Math.floor(Math.random() * arr.length)];
  const snap = (v, st) => Math.round(v / st) * st;
  function randomProc(ps, cooling) {
    const c = cooling != null ? cooling : pick(ps.coolings);
    let temper = 0;
    if (!ps.temperOff && c >= 2) temper = snap(rnd(150, 705), 5);
    return { cooling: c, aust_T: snap(c >= 2 ? rnd(800, 890) : rnd(830, 925), 5), temper_T: temper, temper_h: ps.temper_h, size_mm: ps.size };
  }
  function repair(ind, b, ps) {
    for (const e of EL) ind.comp[e] = Math.min(Math.max(ind.comp[e], b[e][0]), b[e][1]);
    ind.comp.B = snap(ind.comp.B, 0.0005); for (const e of EL) if (e !== "B") ind.comp[e] = Math.round(ind.comp[e] * 1000) / 1000;
    if (!ps.coolings.includes(ind.proc.cooling)) ind.proc.cooling = pick(ps.coolings);
    if (ind.proc.cooling < 2 || ps.temperOff) ind.proc.temper_T = 0;      // 풀림·노멀라이징 뒤 뜨임은 하지 않음
    return ind;
  }
  const yieldUI = () => new Promise(r => setTimeout(r, 0));

  // 실존 강종 + 최적 열처리: 거친 격자로 모두 훑고, 상위 몇 개만 촘촘히 다듬음
  const COARSE_T = [0, 205, 315, 425, 540, 650], FINE_T = [0, 150, 205, 260, 315, 370, 425, 480, 540, 595, 650, 705];
  function bestProcFor(spec, p, ps, temps0) {
    let best = null;
    for (const c of ps.coolings) {
      const temps = c >= 2 && !ps.temperOff ? temps0 : [0];
      for (const T of temps) {
        const proc = { cooling: c, aust_T: p.proc.aust_T, temper_T: T, temper_h: ps.temper_h, size_mm: ps.size };
        const r = score(spec, p.comp, proc);
        if (!best || r.s > best.r.s) best = { preset: p, comp: { ...p.comp }, proc, r };
      }
    }
    return best;
  }
  function allowedPresets(spec) {
    return D.presets.filter(p => !spec.exclude.some(e => (p.comp[e] || 0) >= 0.15) &&
      !Object.entries(spec.bounds).some(([e, [lo, hi]]) => (p.comp[e] || 0) < lo - 1e-9 || (p.comp[e] || 0) > hi + 1e-9));
  }

  // 마지막 다듬기: 가장 좋은 설계를 조금씩 바꿔 보며 점수가 오르면 받아들임(언덕 오르기)
  function polish(spec, ind, b, ps, iters) {
    let cur = ind;
    for (let i = 0; i < iters; i++) {
      const cand = { comp: { ...cur.comp }, proc: { ...cur.proc } };
      const k = Math.random();
      if (k < 0.7) {
        const e = pick(EL), span = (b[e][1] - b[e][0]) * 0.06;
        cand.comp[e] += (Math.random() - 0.5) * 2 * span;
        if (Math.random() < 0.3) { const e2 = pick(EL); cand.comp[e2] += (Math.random() - 0.5) * 2 * (b[e2][1] - b[e2][0]) * 0.06; }
      } else if (k < 0.9 && cand.proc.temper_T > 0) cand.proc.temper_T = snap(Math.min(705, Math.max(150, cand.proc.temper_T + (Math.random() - 0.5) * 50)), 5);
      else cand.proc.aust_T = snap(Math.min(925, Math.max(790, cand.proc.aust_T + (Math.random() - 0.5) * 30)), 5);
      repair(cand, b, ps);
      cand.r = score(spec, cand.comp, cand.proc);
      if (cand.r.s > cur.r.s) cur = cand;
    }
    return cur;
  }

  async function search(spec, onProgress, opts = {}) {
    await E.ready;
    const b = elBounds(spec), ps = procSpace(spec);
    const POP = opts.pop || 90, GEN = opts.gen || 22;
    const prog = f => onProgress && onProgress(Math.min(f, 1));
    // 1) 실존 강종을 먼저 훑어서 좋은 출발점으로 삼음 (거친 격자 → 상위 12개만 촘촘히)
    const cands = allowedPresets(spec);
    let steels = [];
    for (let i = 0; i < cands.length; i++) {
      const bp = bestProcFor(spec, cands[i], ps, COARSE_T); if (bp) steels.push(bp);
      if (i % 20 === 19) { prog(0.18 * i / cands.length); await yieldUI(); }
    }
    steels.sort((x, y) => y.r.s - x.r.s);
    steels = steels.map((x, i) => i < 12 ? (bestProcFor(spec, x.preset, ps, FINE_T) || x) : x).sort((x, y) => y.r.s - x.r.s);
    prog(0.2);
    // 2) 유전 알고리즘: 상위 강종 + 학습 데이터 조성에서 출발
    const base = E.trainComps.filter(c => spec.exclude.every(e => (c[e] || 0) < 0.15));
    // 내후성·원료비 한도 조건은 처음부터 두 번 따로 돌려 운 나쁘게 놓치는 일을 줄임
    const rounds = spec.minCI != null || spec.maxCost != null ? 2 : 1;   // 용접 조건은 두 번 돌려도 나아지지 않아(시험 결과) 제외
    const POPR = rounds > 1 ? Math.round(POP * 0.75) : POP;
    const runGA = async (round) => {
    let pop = (round === 0 ? steels.slice(0, 6) : []).map(x => repair({ comp: { ...x.comp }, proc: { ...x.proc }, r: x.r }, b, ps));
    pop.forEach(x => { x.r = null; });
    while (pop.length < POPR) {
      const c0 = base.length ? pick(base) : Object.fromEntries(EL.map(e => [e, rnd(...b[e])]));
      const ind = { comp: { ...c0 }, proc: randomProc(ps) };
      // 내후성 조건이면 내후성에 효과 있는 원소(Cu·Ni·Cr·Si)를 넣은 후보를 4분의 1쯤 섞어 출발 (좁은 만족 구간을 놓치지 않게)
      if (spec.minCI != null && Math.random() < 0.25) {
        const lift = { Cu: [0.25, 0.5], Ni: [0.3, 1.0], Cr: [0.4, 1.2], Si: [0.3, 0.6] };
        for (const [e, [lo, hi]] of Object.entries(lift)) if (!spec.exclude.includes(e) && b[e] && b[e][1] > 0) ind.comp[e] = Math.max(ind.comp[e], rnd(lo, Math.min(hi, b[e][1])));
      }
      pop.push(repair(ind, b, ps));
    }
    const evalAll = async (arr, g) => { for (let i = 0; i < arr.length; i++) { if (!arr[i].r) arr[i].r = score(spec, arr[i].comp, arr[i].proc); if (i % 20 === 19) { prog(0.2 + 0.65 * (g + i / arr.length) / (GEN + 1)); await yieldUI(); } } };
    await evalAll(pop, 0);
    let bestS = -1, still = 0;
    for (let g = 1; g <= GEN + 10; g++) {      // 어려운 조건(목표 만족 90% 미만)이면 10세대 더
      pop.sort((x, y) => y.r.s - x.r.s);
      // 더 나아지지 않고 이미 목표를 거의 채웠으면 일찍 끝냄
      if (pop[0].r.s > bestS * 1.002) { bestS = pop[0].r.s; still = 0; } else still++;
      if (still >= 4 && pop[0].r.p >= 0.97 && g >= 6) break;
      if (g > GEN && pop[0].r.p >= 0.9) break;
      const next = pop.slice(0, Math.round(POPR * 0.15)).map(x => x);       // 엘리트
      const tour = () => { const a = pick(pop), c = pick(pop); return a.r.s > c.r.s ? a : c; };
      while (next.length < POPR) {
        const a = tour(), c = tour(), child = { comp: {}, proc: {} };
        for (const e of EL) child.comp[e] = Math.random() < 0.5 ? a.comp[e] : c.comp[e];
        for (const k of Object.keys(a.proc)) child.proc[k] = Math.random() < 0.5 ? a.proc[k] : c.proc[k];
        const strength = Math.max(0.15, 1 - g / (GEN + 4));
        for (const e of EL) if (Math.random() < 0.25) child.comp[e] += (Math.random() - 0.5) * (b[e][1] - b[e][0]) * 0.25 * strength;
        if (Math.random() < 0.3) child.proc.temper_T = child.proc.temper_T > 0 ? snap(Math.min(705, Math.max(150, child.proc.temper_T + (Math.random() - 0.5) * 160 * strength)), 5) : snap(rnd(150, 705), 5);
        if (Math.random() < 0.15) child.proc.aust_T = snap(Math.min(925, Math.max(790, child.proc.aust_T + (Math.random() - 0.5) * 60)), 5);
        if (Math.random() < 0.1) child.proc.cooling = pick(ps.coolings);
        next.push(repair(child, b, ps));
      }
      pop = next;
      await evalAll(pop, g);
    }
    return pop;
    };
    let pop = [];
    for (let r = 0; r < rounds; r++) pop = pop.concat(await runGA(r));
    pop.sort((x, y) => y.r.s - x.r.s);
    // 3) 서로 다른 후보 3개를 고른 뒤 각각 다듬음
    const far = (x, y) => EL.reduce((a, e) => a + ((x.comp[e] - y.comp[e]) / ((E.bounds[e][1] - E.bounds[e][0]) || 1)) ** 2, 0) > 0.01 || Math.abs(x.proc.temper_T - y.proc.temper_T) > 40 || x.proc.cooling !== y.proc.cooling;
    // 어려운 조건(용접·내후성·목표 미달)은 후보를 넓게 잡아 여러 곳에서 출발해 다듬고, 다듬은 뒤 상위 3개를 고름
    const hard = spec.weld || spec.minCI != null || spec.maxCost != null || pop[0].r.p < 0.9;
    const want = opts.n || 3, poolN = hard ? 8 : want;
    let designs = [];
    for (const x of pop) { if (designs.length >= poolN) break; if (designs.every(d => far(d, x))) designs.push(x); }
    prog(0.88); await yieldUI();
    const iters = opts.polish ?? (hard ? 260 : 120);
    designs = designs.map(d => polish(spec, d, b, ps, iters));
    designs.sort((x, y) => y.r.s - x.r.s);
    const picked = [];
    for (const x of designs) { if (picked.length >= want) break; if (picked.every(d => far(d, x))) picked.push(x); }
    for (const x of designs) { if (picked.length >= want) break; if (!picked.includes(x)) picked.push(x); }   // 다듬은 뒤 비슷해졌어도 3개는 보여 줌
    designs = picked;
    prog(1);
    return { designs, steels: steels.slice(0, opts.n || 3) };
  }

  // ---------------------------------------------------------------- 설명 문장
  function explain(x, spec) {
    const c = x.comp, info = D.elementInfo, parts = [];
    const main = EL.filter(e => e !== "C" && c[e] >= (e === "B" ? 0.0005 : e === "V" ? 0.05 : 0.3)).sort((a, b) => c[b] / E.bounds[b][1] - c[a] / E.bounds[a][1]).slice(0, 3);
    parts.push(`탄소 ${+c.C.toFixed(2)}%${c.C >= 0.5 ? "로 강도를 크게 끌어올리고" : c.C >= 0.3 ? "로 담금질 강도를 확보하고" : "로 인성·용접성을 지키고"}`);
    if (main.length) parts.push(main.map(e => `${e} ${+c[e].toFixed(e === "B" ? 4 : 2)}%(${info[e][0]})`).join(", ") + "를 더했습니다");
    else parts.push("합금 원소를 거의 넣지 않아 값이 쌉니다");
    const p = x.proc;
    let ht = p.cooling >= 2 ? `${Math.round(p.aust_T)}°C에서 ${p.cooling === 3 ? "수냉" : "오일"} 담금질` : p.cooling === 1 ? "노멀라이징(공냉)" : "풀림(노냉)";
    if (p.temper_T > 0) ht += ` 후 ${Math.round(p.temper_T)}°C 뜨임${p.temper_T >= 540 ? "으로 인성을 살렸습니다" : p.temper_T >= 400 ? "으로 강도와 인성의 균형을 맞췄습니다" : p.temper_T <= 205 ? "(저온 뜨임)으로 경도를 유지했습니다" : ""}`;
    return parts.join(" ") + ". " + ht + ".";
  }

  window.Designer = { parse, search, score, explain, TNAME, UNIT };
})();
