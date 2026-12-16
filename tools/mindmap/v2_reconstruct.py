"""A compact, gold-blind route reconstruction with literal source-span recovery."""
from collections import Counter
from difflib import SequenceMatcher
import math
import re
import unicodedata


def span(text, quote):
    """Map a JSON-printed excerpt back to its exact source, allowing typographic quotes and spaces."""
    if not isinstance(quote,str) or not quote.strip():
        return None
    if quote in text:
        return quote
    alphabet = str.maketrans({"‘":"'","’":"'","“":'"',"”":'"'})
    def fold(value):
        chars, locs = [], []
        for i,c in enumerate(value):
            for ch in unicodedata.normalize("NFKC",c).translate(alphabet):
                if not ch.isspace():
                    chars.append(ch)
                    locs.append(i)
        return "".join(chars),locs
    a,locs=fold(text)
    b,_=fold(quote)
    at = a.find(b)
    if at < 0 or not b:
        return None
    return text[locs[at]:locs[at+len(b)-1]+1]


def hints(query, bank):
    """Build a lexical shortlist only from visible text, never from proposed evidence or relations."""
    def gram(s):
        s="".join(re.findall("[가-힣a-z0-9]+",s.lower()))
        return {s[i:i+n] for n in (2,3,4) for i in range(len(s)-n+1)}
    tokens={k:gram(m["text"]) for k,m in bank.items()}
    df=Counter(term for group in tokens.values() for term in group)
    def score(a,b):
        return sum(len(t)*math.log1p(len(bank)/df[t])**2 for t in sorted(a&b))
    qtokens=gram(query)
    primary=sorted(tokens,key=lambda k:-score(qtokens,tokens[k]))[:3]
    out=[]
    for k in primary:
        # A rare shared name, rather than a ubiquitous phrase, connects candidate cards.
        own={t for t in tokens[k] if df[t] <= 5 and t not in qtokens}
        linked=sorted((j for j in tokens if j!=k),key=lambda j:-score(own,tokens[j]))[:3]
        out.append([k,*[j for j in linked if score(own,tokens[j])>0]])
    return out


def reconstruct(raw, q, ids, bank, recent):
    """Resolve blind statements to real cards before comparing them with the annotation."""
    op=raw["op"]
    if op=="HOLD":
        return None,"모호함","독립 모델이 해석을 보류함"
    if op in ("MISSING","LOCAL"):
        if raw["facts"] or raw["first"] or raw["who"]:
            return None,"판정형식","STOP에 실제 기억을 함께 지정함"
        quote=""
        if op=="LOCAL":
            quote=next((span(t,raw["local"]) for t in [q["query"],*[m[2] for m in recent]]
                        if span(t,raw["local"])),None)
            if not quote:return None,"인용형식","독립 LOCAL 증명을 현재 발화에서 복원하지 못함"
        return {"action":"STOP","stop":"current_context_sufficient" if op=="LOCAL" else "no_useful_memory",
                "sets":[],"gates":[],"context_quote":quote,"reason":quote or "현재 후보에 해당 정보가 없음"},None,None
    if op not in ("ONE","ALL","ANY","CHAIN") or not raw["facts"]:
        return None,"판정형식","독립 READ에 유효한 사실이 없음"
    if op in ("ONE","CHAIN") and len(raw["facts"])!=1:
        return None,"판정형식","단일 최종 사실로 복원되지 않음"
    evidence=[]
    normalized=[]
    for fact in raw["facts"]:
        mid=ids.get(fact["id"])
        quote=span(bank[mid]["text"],fact["value"]) if mid in bank else None
        if not quote:
            matches=[(k,span(m["text"],fact["value"])) for k,m in bank.items() if span(m["text"],fact["value"])]
            if len(matches)!=1:
                return None,"인용형식","독립 답 구절을 유일한 실제 후보에 연결하지 못함"
            mid,quote=matches[0]
        normalized.append({"reported_id":fact["id"],"id":mid,"reported_quote":fact["value"],"exact_span":quote})
        evidence.append({"id":mid,"quote":quote})
    if len({w["id"] for w in evidence})!=len(evidence):
        return None,"판정형식","독립 답에서 같은 카드를 중복 지정함"
    gates=[]
    if op=="CHAIN":
        lead, cue, who=ids.get(raw["first"]),raw["cue"],raw["who"].strip(" ‘'’\"“”")
        if not cue and lead in bank and who and span(bank[lead]["text"],who):
            # The verifier independently named the first card, connector and downstream answer.
            # Recover only a uniquely anchored verbatim situation already present in the question.
            matches=SequenceMatcher(None,q["query"],bank[lead]["text"],autojunk=False).get_matching_blocks()
            for match in sorted(matches,key=lambda m:-m.size):
                piece=q["query"][match.a:match.a+match.size].strip(" .,?!‘’")
                if len(re.sub(r"\W","",piece))>=5 and sum(bool(span(m["text"],piece)) for m in bank.values())==1:
                    cue=piece
                    normalized.append({"field":"cue","reported_quote":"","exact_span":piece,"id":lead})
                    break
        if not who or not cue or not any(span(t,cue) for t in [q["query"],*[m[2] for m in recent]]):
            return None,"연결의미","독립 풀이가 지목한 상황이 현재 질문 또는 최근 발화에 없음"
        leads=[k for k,m in bank.items() if span(m["text"],cue) and span(m["text"],who)]
        if lead not in leads:
            if len(leads)!=1:return None,"연결의미","상황과 새 대상이 동시에 있는 첫 카드를 유일하게 찾지 못함"
            lead=leads[0]
        target=evidence[0]["id"]
        if lead==target or not span(bank[target]["text"],who):
            return None,"연결의미","첫 카드에서 얻은 명칭이 후속 답의 카드에 이어지지 않음"
        evidence.insert(0,{"id":lead,"quote":span(bank[lead]["text"],who)})
        gates=[[lead,target]]
    groups=[[w] for w in evidence] if op=="ANY" else [evidence]
    return {"action":"READ","stop":"none","sets":groups,"gates":gates,"context_quote":"",
            "reason":" / ".join(v["value"] for v in raw["facts"]),"normalized_spans":normalized},None,None
