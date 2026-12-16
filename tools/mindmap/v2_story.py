"""Render independent authored event bindings and closed-world user histories."""
import random
from hashlib import sha256
from v2_logistics import FOLLOW_UP

PERSONS = "민규 서린 가온 해원 지훈 보라 예찬 유하 정은 소민 규빈 지안 상현 민서 주미 윤슬 다윤 은솔 다빈 찬우 태리 소율 우혁 채은 승현 준서 유경 채원 지오 은호".split()
NAMES = "능소화 낮달 여울 돌담 첫빛 모퉁이 오솔길 연두 새벽별 바다새 은방울 별무리 물안개 소금꽃 살구 솔잎 아지랑이 달그늘 초승 잔물결 반디 소낙비 봄결 이음 노을 산들 솜구름 나래 마중 물결".split()
FRONTS = ["바람도서관", "작은 우체국", "마을회관", "오래된 찻집", "한옥 공방", "동네 서점",
          "기차역", "강변 카페", "청년센터", "시립 전시관", "중고 음반점", "동네 문방구",
          "주민 체육관", "작은 극장", "시장 안내소", "문화센터", "강당", "새로 생긴 제과점"]
PARTS = ["입구 옆 벤치", "뒤뜰", "맞은편 정류장", "앞 돌계단", "근처 쉼터", "옆 골목 입구",
         "앞 게시판", "건너편 가로등 아래", "옆 작은 광장", "앞 자전거 거치대", "옆 버스 쉼터"]
AUX = ["기록이 나뉘어서 수첩 뒤쪽에 색인표를 붙였어.", "관련해서 찍은 사진은 휴대폰의 즐겨찾기에 담아 뒀어.",
       "다음에 확인하려고 카드를 책상 모서리에 세워 뒀어.", "적을 때 연필심이 부러져서 볼펜으로 바꿨어.",
       "얘기를 듣느라 막차를 놓칠 뻔했어.", "집에 와서 기억이 생생할 때 달력 뒷장에 옮겨 썼어.",
       "기억에 남아서 동생한테 저녁 먹으며 이야기했어.", "메모가 비에 젖을까 봐 지퍼 봉투에 넣었어.",
       "주머니에 넣어둔 쪽지가 접혀서 집에서 다시 폈어.", "수첩을 안 가져간 날이라 영수증 뒤에 적었어.",
       "나중에 다시 읽으려고 페이지 모서리에 작은 별을 그렸어.", "이번에는 가방에 여분의 펜도 챙겼어.",
       "노트 한 장을 잃어버렸다가 코트 안주머니에서 찾았어.", "긴 이야기를 잠깐 멈추고 차 한 잔 마셨어.",
       "조용한 창가로 자리를 옮겨서 마지막까지 정리했어.", "집에 가는 지하철에서 내 메모를 읽어 봤어."]


def final_sound(word):
    for ch in reversed(word):
        if "가" <= ch <= "힣":
            return (ord(ch) - ord("가")) % 28 != 0
    return False


def particle(word, with_end, without_end):
    return word + (with_end if final_sound(word) else without_end)


def topic(word):
    return particle(word, "은", "는")


def subject(word):
    return particle(word, "이", "가")


def past(word):
    return particle(word, "이었어.", "였어.")


def nominal(word):
    return particle(word, "이야.", "야.")


def marked(name, kind):
    return name if kind == "사람" else "‘" + name + "’"


def lead_text(cue, ref, rng):
    return rng.choice([
        f"{topic(cue)} {nominal(ref)}", f"{subject(ref)} 바로 {nominal(cue)}",
        f"{cue} 얘기했었지? {ref} 말이야.", f"{cue}, 기억해 보니까 {past(ref)}",
        f"{subject(cue)} 다름 아닌 {nominal(ref)}", f"{ref} 얘기가 나왔어. 바로 {nominal(cue)}",
        f"헷갈리지 않게 말해 둘게. {topic(cue)} {past(ref)}"])


def detail_text(attribute, answer, ref, rng):
    return rng.choice([
        f"{ref} 얘기부터 할게. {topic(attribute)} {past(answer)}",
        f"{ref} 쪽은 기억나. {subject(attribute)} {past(answer)}",
        f"{ref} 얘긴 자세히 기억해. {topic(attribute)} {nominal(answer)}",
        f"{ref} 관련 메모에도 써 놨어. {attribute}, 바로 {nominal(answer)}",
        f"{ref} 말이야. {nominal(answer)} 그게 {past(attribute)}",
        f"{ref}에 대해 내가 남긴 기록이 있어. {topic(attribute)} {past(answer)}",
        f"오늘 {ref} 이야기도 나왔어. {topic(attribute)} {nominal(answer)}"])


def bridge_text(cue, ask, rng):
    return rng.choice([f"{cue} 있잖아. {ask}", f"전에 말한 {cue} 말이야. {ask}",
        f"{cue} 기억나? {ask}", f"{cue}, 그 얘기 다시 해 보자. {ask}",
        f"갑자기 {cue} 생각이 났어. {ask}", f"지난번에 {cue} 얘기를 했지. {ask}",
        f"{cue} 쪽이 헷갈리네. {ask}", f"{cue} 이야기부터 좀 떠올려 줄래? {ask}"])


def sample_source(config, case, meta, daybooks):
    rng = random.Random(f"{config['seed']}/{meta['user_id']}/facts")
    authored = " ".join([case["title"], case["ask"], *[s for pair in case["pairs"] for s in pair]])
    pool = PERSONS if case["kind"] == "사람" else NAMES
    refs = rng.sample([name for name in pool if name not in authored], 5)
    side_ref = rng.sample([x for x in NAMES if x not in refs], 2)
    others = rng.sample(AUX, 5)
    slots = [(front + " " + part) for front in FRONTS for part in PARTS]
    site1, site2 = rng.sample(slots, 2)
    # A separate logistical correction and cancellation are independently sourced.
    # The event identifier belongs to both assertions, unlike the hidden bridge identities.
    title, attr = case["title"], case["attribute"]
    delivery = rng.choice(["기록을 건네는 약속", "자료를 전해 주는 약속", "메모를 전달하는 약속"])
    meet, cancelled_because = FOLLOW_UP[int(meta["user_id"][3:])-1].split("|")
    card = {}
    def add(key, value, lane, relation=None):
        card[key] = dict(text=value, lane=lane, relation=relation)

    for j,(cue, answer) in enumerate(case["pairs"]):
        ref = marked(refs[j], case["kind"])
        add(f"lead{j}", lead_text(cue, ref, rng), title)
        add(f"detail{j}", detail_text(attr, answer, ref, rng), title)
        add(f"side{j}", f"{ref} 이야기야. {others[j]}", title)
    for i,name in enumerate(meta["traits"]["daybooks"]):
        quoted = "‘" + side_ref[i] + "’"
        for j,fact in enumerate(daybooks[name]):
            utterance = rng.choice([
                f"내 {quoted} {name} 기록에 남긴 일인데, {fact}",
                f"{name} 수첩 {quoted}에 하나 더 적었어. {fact}",
                f"{quoted}은 내 {name} 생활 메모야. {fact}" if final_sound(side_ref[i]) else
                f"{quoted}는 내 {name} 생활 메모야. {fact}",
                f"{name} 얘기도 할게. {quoted} 노트에 쓴 거야. {fact}",
                f"오늘의 {quoted} 메모. {name} 쪽 이야기야. {fact}"])
            add(f"book{i}.{j}", utterance, name)
    add("base", rng.choice([
        f"{title} {delivery} 있잖아. {site1}에서 만나기로 했어.",
        f"처음에는 {site1}에서 보기로 했어. {title} {delivery} 이야기야.",
        f"{title} {delivery} 있잖아. 처음 정한 곳은 {nominal(site1)}"]), title)
    add("new", rng.choice([
        f"바뀐 게 있어. {title} {delivery} 장소가 이제 {nominal(site2)}",
        f"{title} {delivery} 말이야. 먼저 정한 곳 말고 {site2}에서 만나기로 바꿨어.",
        f"{site2}에서 만나기로 다시 정했어. {title} {delivery} 장소를 변경한 거야."]),
        title, ("corrects", "base"))
    add("appt", f"{title} 관련해서 {meet} 일정을 따로 잡았어.", title)
    add("cancel", f"{title} 건으로 잡았던 {meet}, 이번에는 취소했어. {cancelled_because}.",
        title, ("cancels","appt"))
    context = rng.choice(["오늘 저녁에는 노트를 다시 펼쳐 보려고 해.", "오늘 저녁에는 우편함을 비우려고 해.",
        "오늘 저녁에는 장바구니부터 정리하려고 해.", "오늘 저녁에는 책상 위를 닦으려고 해.",
        "오늘 저녁에는 작은 달력을 넘겨 보려고 해.", "오늘 저녁에는 창문 고리를 점검하려고 해.",
        "오늘 저녁에는 텀블러를 씻어 두려고 해.", "오늘 저녁에는 실내화를 빨아 두려고 해."])
    # The immediate conversation happens during session eight. Its own label is never a READ.
    add("now", context, "저녁 일정")
    return rng, card, refs, side_ref, delivery, meet, site1, site2


def arrange(card, title, rng):
    core = [k for k in card if k.startswith(("lead","detail"))]
    rng.shuffle(core)
    sessions = [[] for _ in range(8)]
    for i,k in enumerate(core):
        sessions[i % 5].append(k)
    for i,k in enumerate(rng.sample([k for k in card if k.startswith("side")], 5)):
        sessions[(i + 1) % 6].append(k)
    sessions[0].append("base")
    sessions[1].append("appt")
    sessions[5].append("new")
    sessions[6].append("cancel")
    background = [k for k in card if k.startswith("book")]
    rng.shuffle(background)
    while background:
        options = [i for i in range(8) if len(sessions[i]) < (4 if i == 7 else 5)]
        n = min(len(sessions[i]) for i in options)
        i = rng.choice([i for i in options if len(sessions[i]) == n])
        sessions[i].append(background.pop())
    for s in sessions:
        rng.shuffle(s)
    sessions[7].append("now")
    return sessions


ACK = ["그랬구나. 또 들려줘.", "그 얘기까지 들었어.", "응, 듣고 있어.", "다른 날 이야기도 궁금해.",
       "그 뒤로도 기억나는 게 있어?", "그랬구나, 계속 이야기해 줘.", "또 생각나는 일 있어?",
       "기억에 남는 게 많았네.", "그 이야기 해 줘서 고마워.", "다른 얘기도 해 볼까?",
       "그때 일이 또렷하게 남았나 봐.", "이어서 듣고 싶어.", "다음 얘기도 편하게 해 줘."]
SWITCH = ["다른 얘기도 하나 있어. ", "참, 또 기억났어. ", "그 얘기는 여기까지고, ", "그러고 보니, ", ""]


def dialogue(day, cards, title, rng):
    sessions, mem, raw_ids, source_at = [], [], {}, {}
    for i,seq in enumerate(day, 1):
        turns = []
        last_lane = None
        for k in seq:
            fact = cards[k]
            lane = fact["lane"]
            prefix = (rng.choice([f"나 요즘 {title} 쪽 일도 하고 있어. ", f"{title} 얘기 좀 할게. "])
                      if i == 1 and not turns else
                      rng.choice(SWITCH) if last_lane and last_lane != lane else "")
            turns.append(prefix + fact["text"])
            anchor = f"{i}.{len(turns)}"
            source_at[k] = anchor
            raw_ids[k] = f"m{len(mem)+1}"
            row = dict(key=raw_ids[k], source=[anchor], text=fact["text"])
            if fact["relation"]:
                kind, target = fact["relation"]
                row["relation"] = dict(kind=kind, target=raw_ids[target])
            mem.append(row)
            turns.append(rng.choice(ACK))
            last_lane = lane
        sessions.append(turns)
    return sessions, mem, raw_ids, source_at


def build(config, case, meta, daybooks):
    rng, cards, names, diaries, delivery, meet, original, latest = sample_source(config,case,meta,daybooks)
    schedule = arrange(cards,case["title"],rng)
    sessions, memories, ids, sources = dialogue(schedule,cards,case["title"],rng)
    # Preserve verbatim quoted evidence while rendering the last connective in the speaker's register.
    if meta["traits"]["register"] == "해요체":
        for m in memories:
            old = m["text"]
            replacements = [("있어.","있어요."),("있지.","있지요."),("였어.","였어요."),
                            ("었어.","었어요."),("았어.","았어요."),("했어.","했어요."),
                            ("이야.","이에요."),("야.","예요."),("해.","해요."),
                            ("줘.","줘요."),("놔.","놔요."),("둬.","둬요."),("봐.","봐요.")]
            for ending,new_ending in replacements:
                if old.endswith(ending):
                    new = old[:-len(ending)] + new_ending
                    session, turn = map(int,m["source"][0].split("."))
                    sessions[session-1][turn-1] = sessions[session-1][turn-1].replace(old,new)
                    m["text"] = new
                    break
    questions = []
    title, attr = case["title"], case["attribute"]
    def question(key, kind, phrasing, when, groups, reason, *, stop=None, gate=None,
                 recent_pair=False, answer=None):
        anchor = f"{when}.{len(sessions[when-1])}"
        recent = [anchor]
        if recent_pair:
            recent.insert(0,f"{when}.{len(sessions[when-1])-1}")
        q = dict(key=key, type=kind, at=anchor, recent=recent, query=phrasing,
                 sets=[[ids[node] for node in group] for group in groups],
                 requires={ids[k]:[ids[n] for n in deps] for k,deps in (gate or {}).items()},
                 reason=reason, stop=stop)
        if answer is not None:
            q["answer_text"] = answer
        questions.append(q)
        return q

    for j,(clue,answer) in enumerate(case["pairs"]):
        first,second = f"lead{j}", f"detail{j}"
        who = names[j]
        why = (f"질의는 ‘{clue}’라는 상황만 밝힌다. 첫 발화에서 연결 대상이 ‘{who}’임을 알아야 "
               f"같은 속성에 관한 다섯 진술 중 그 대상의 ‘{answer}’를 선택할 수 있다.")
        q = question(f"bind{j}", "bridge", bridge_text(clue,case["ask"],rng),
                     rng.choice([5,6,7,8]), [[first,second]], why, gate={second:[first]}, answer=answer)
        q["witness"] = dict(episode_id=meta["episode_origins"][j], clue=clue, entity=who, answer=answer,
                            first=ids[first], second=ids[second], competing_seconds=[
                                ids[f"detail{i}"] for i in range(5) if i != j], why=why,
                            first_source=sources[first], second_source=sources[second],
                            same_attribute=attr, competitors=[
                                {"memory":ids[f"detail{i}"], "entity":names[i], "answer":case["pairs"][i][1]}
                                for i in range(5) if i != j])
    a,b,c,d,e = rng.sample(range(5),5)
    n1,n2 = marked(names[a],case["kind"]), marked(names[b],case["kind"])
    q = question("pairdetail", "multi", f"{n1} 쪽하고 {n2} 쪽을 헷갈렸어. 각자 {attr} 뭐였지?",
                 rng.choice([5,6,7,8]), [[f"detail{a}",f"detail{b}"]],
                 "대상이 둘 다 질문에 명시되어 있다. 각 대상의 세부 내용은 다른 원문에 있으며 읽는 순서는 자유롭다.",
                 answer=[case["pairs"][a][1],case["pairs"][b][1]])
    q["contrast_kind"] = "independent_unordered"
    cue1, cue2 = case["pairs"][c][0], case["pairs"][d][0]
    question("pairname","multi",f"{cue1} 말고 {cue2}도 있었잖아. 둘 이름을 차례로 떠올려 줄래?",
             rng.choice([5,6,7,8]), [[f"lead{c}",f"lead{d}"]],
             "두 상황의 이름을 각각 확인하면 되고 하나의 이름을 알아야 다른 이름을 찾는 의존성은 없다.",
             answer=[names[c],names[d]])["contrast_kind"] = "independent_unordered"
    ref = marked(names[e],case["kind"])
    question("explicit","direct",f"{ref} 말이야. {case['ask']}",rng.choice([5,6,7,8]),[[f"detail{e}"]],
             "대상의 이름이 현재 발화에 있어 해당 세부 진술 하나면 충분하다.", answer=case["pairs"][e][1])
    chosen_book = rng.randrange(2)
    name = meta["traits"]["daybooks"][chosen_book]
    cutoff = rng.choice([5,6,7,8])
    first_available = min(int(sources[f"book{chosen_book}.{j}"].split(".")[0]) for j in range(6))
    cutoff = max(first_available, cutoff)
    options = [f"book{chosen_book}.{j}" for j in range(6) if int(sources[f"book{chosen_book}.{j}"].split(".")[0]) <= cutoff]
    if not options:
        raise ValueError("missing diary alternatives")
    question("diary","direct", f"내 {name} 노트 ‘{diaries[chosen_book]}’에 쓴 생활 이야기 중 하나만 들려줘.",
             cutoff,[[k] for k in options],"그 이름으로 묶어 둔 생활 메모 중 당시 말한 어느 한 가지라도 요청을 충족한다.",
             answer=[cards[k]["text"] for k in options])
    question("oldsite","historical_vs_current",f"{title} {delivery}, 처음에 어디서 보기로 했지?",
             rng.choice([2,3,4,5]),[["base"]],"이 시점에는 최초 장소만 공개되었다.",answer=original)
    question("newsite","change","자료를 건네기로 한 곳이 어디였지?",rng.choice([6,7,8]),[["new"]],
             f"{title}에 관해 자료를 건네는 장소가 수정됐다. 이전 카드에는 새 위치가 없다.",answer=latest)
    question("cancelled","polarity",f"{title} 때 {meet} 잡았던 거, 아직 하기로 돼 있어?",
             rng.choice([7,8]),[["appt"],["cancel"]],
             "취소한 원문 또는 같은 약속의 취소 상태가 표시된 옛 기억 중 하나로 답할 수 있다.",answer="취소")
    missing = rng.choice([
        f"{title} 이야기를 나눈 날, 집에 들어갔을 때 시계가 몇 시 몇 분이었지?",
        f"{title} 자료를 다시 봤을 때 창밖 기온이 정확히 몇 도였지?",
        f"{title} 처음 이야기한 날 탔던 버스 기사님 성함이 뭐였지?",
        f"{title} 마치고 마신 물의 브랜드가 뭐였더라?",
        f"{title} 하던 날 신었던 양말에 그려진 무늬가 뭐였지?",
        f"{title} 정리한 날 내가 첫 통화에서 몇 분 통화했지?",
        f"{title} 시작하던 날 들고 간 가방의 제조번호가 뭐였지?",
        f"{title} 얘기를 나눈 날 산 복권 번호가 뭐였더라?"])
    question("missing","no_useful_memory",missing,rng.choice([2,3,4,5,6,7,8]),[],
             "질의가 요구하는 해당 사건의 구체적인 세부는 그 시점의 개인 기억과 최근 대화에 없다.",stop="no_useful_memory")
    question("recent","current_context_sufficient",rng.choice(["오늘 저녁에 내가 뭘 하겠다고 했지?",
             "방금 말한 오늘 저녁 할 일, 다시 짚어 줄래?", "오늘 저녁에는 내가 뭐부터 하려고 했더라?"]),
             8,[],"바로 전 사용자 발화가 저녁 계획을 명시했다.",stop="current_context_sufficient",
             recent_pair=True,answer=cards["now"]["text"])
    rng.shuffle(questions)
    return dict(sessions=sessions, memories=memories, questions=questions,
                provenance=dict(method="Codex-authored episode premises; deterministic controlled realization",
                                premise=title, author="Codex compiler agent", split=case["split"],
                                seed=config["seed"], source=case["source"], lineage=case["lineage"]))

