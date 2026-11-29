// 처음 보는 문장(고치기 전에는 보지 않은 것)으로 정확도를 재는 시험
window.HOLDOUT = [
  ["텅스텐이랑 다이아몬드 어느 쪽이 더 강해?", "compare", ""], ["구리 황동 비교 좀", "compare", ""], ["알루미늄과 마그네슘은 뭐가 달라요", "compare", ""], ["티타늄 vs 스테인리스 어느게 나아?", "compare", ""],
  ["마그네슘이 얼마나 가벼운지 알려줘", "info", "마그네슘"], ["순철은 어디에 쓰나요", "info", "순철"], ["베릴륨구리가 뭐지?", "info", "베릴륨"], ["고속도강 설명 부탁해", "info", "M2"], ["비정질 금속이란?", "info", "비정질"], ["납은 왜 몸에 안 좋아?", "info", "납"],
  ["다이아몬드 이야기 좀 해줘", "info", "다이아몬드"], ["다이아몬드가 뭘로 만들어졌어?", "info", "다이아몬드"], ["다이아몬드는 철보다 몇 배 단단해?", "info", "다이아몬드"],
  ["티타늄 같은 강철 있을까?", "make", "티타늄"], ["마레이징강만큼 센 철 구할 수 있어?", "make", "마레이징"], ["인코넬 수준으로 버티는 강 설계해줘", "make", "인코넬"], ["텅스텐 정도로 단단한 철 만들어보자", "make", "텅스텐"],
  ["다이아몬드 합성 원리가 궁금해", "made", "다이아몬드"], ["알루미늄은 어떤 과정으로 만들어?", "made", "알루미늄"], ["티타늄 제련 방법", "made", "티타늄"], ["스테인리스는 어떻게 제조하나요", "made", "스테인리스"],
  ["뜨임이랑 담금질 차이점", "terms", ""], ["항복강도 설명해줘", "term", "항복강도"], ["경화능이란 무엇인가요", "term", "경화능"], ["페라이트가 뭐야", "term", "페라이트"], ["오스테나이트 알려줘", "term", "오스테나이트"],
  ["망간은 강철에서 무슨 역할이야", "element", "Mn"], ["바나듐 효과가 뭐야", "element", "V"], ["구리 넣으면 어떻게 되나요", "element", "Cu"], ["붕소를 조금 넣는 이유는?", "element", "B"],
  ["항복 750 이상 연신 12 이상으로", "design", "YS"], ["인장강도 1100 이상 용접도 쉽게", "design", "UTS"], ["연신율 25 이상으로 잘 늘어나는 강", "design", "elong"], ["항복강도 500 이하로 싸게", "design", "YS"],
  ["엄청 강하고 가벼운 강", "design", "YS"], ["진짜 단단한 칼", "design", "UTS"], ["꽤 튼튼한 구조물용 강", "design", "YS"], ["제일 센 강 만들어줘", "design", "YS"],
  ["니켈이랑 몰리브덴 없이 강한 강", "design", "ex:Ni"], ["바나듐 안 쓰고 튼튼하게", "design", "ex:V"], ["크롬 제외하고 항복 800", "design", "ex:Cr"],
  ["볼트 8.8", "design", "YS"], ["12.9 볼트용 강", "design", "YS"], ["기어용 강 추천", "design", "UTS"], ["축 만들 강", "design", "YS"], ["스프링강 찾아줘", "design", "YS"],
  ["처음 왔는데 뭐부터 해야 해?", "chat", ""], ["도움말 보여줘", "chat", ""], ["너는 뭘 할 줄 알아", "chat", ""], ["수고했어 고마워요", "chat", ""],
  ["왜 신뢰도가 낮게 나와?", "faq", ""], ["새 조성은 상평형 계산이 왜 안 돼?", "faq", ""], ["뜨임 온도를 어떻게 정해야 돼", "faq", ""],
  ["고양이 사진 보여줘", "unknown", ""], ["주식 추천해줘", "unknown", ""], ["ㅋㅋㅋㅋㅋ", "unknown", ""],
];
window.runHoldout = function () {
  const bad = [];
  for (const [text, want, extra] of window.HOLDOUT) {
    let n; try { n = NLU.analyze(text, {}); } catch (e) { n = { intent: "ERROR " + e.message }; }
    let ok = n.intent === want;
    if (ok && extra) {
      if (extra.startsWith("ex:")) ok = !!(n.spec && n.spec.exclude.includes(extra.slice(3)));
      else if (["YS", "UTS", "elong"].includes(extra)) ok = !!(n.spec && n.spec.goals[extra]);
      else if (n.intent === "element") ok = n.el && n.el.id === extra;
      else if (n.intent === "term") ok = n.ent && n.ent.id.includes(extra);
      else if (n.ent) ok = n.ent.name.includes(extra); else ok = false;
    }
    if (!ok) bad.push(`${text}  → 얻음 ${n.intent}${n.ent ? "[" + n.ent.name + "]" : ""}${n.spec ? " goals=" + JSON.stringify(n.spec.goals) + " ex=" + n.spec.exclude : ""}  / 기대 ${want} ${extra}`);
  }
  return { total: window.HOLDOUT.length, wrong: bad.length, acc: +(100 * (1 - bad.length / window.HOLDOUT.length)).toFixed(1), bad };
};
