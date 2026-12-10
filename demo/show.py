"""Helpers the demo script calls: show a compiled rule, and a live /decide answer."""
import json
import sys

sys.path.insert(0, __file__.rsplit("/demo/", 1)[0])

B, C, G, Y, M, R = "\033[1m", "\033[36m", "\033[32m", "\033[33m", "\033[35m", "\033[0m"


def compile_demo():
    from app.heuristic import parse_condition
    from app.compiler import parse_outcome
    text = ("If the customer has failed to log in 2 or more times in the 45 minutes before this "
            "event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as "
            "an account takeover, and keep checking the rest.")
    print(f"{Y}Spoken rule (RULES_UPDATE, Night 0):{R}")
    print(f'  "{text}"\n')
    d, r, f, s = parse_outcome(text)
    rule = {"when": parse_condition(text), "then": {"decision": d, "reason": r, "freeze": f}, "stop": s}
    print(f"{G}Compiled rule:{R}")
    print(json.dumps(rule, indent=2))


def decide_demo(url):
    import httpx
    night = json.load(open("problem_set/Night_Watch_Night_0.json"))
    with httpx.Client(base_url=url, timeout=10) as c:
        for d in night["deliveries"]:
            ev = dict(d["event"], session_id="DEMO-1")
            r = c.post("/decide", json=ev)
            body = r.json()
            tag = f"{C}seq {ev['seq']:>2} {ev['type']:<14}{R}"
            if ev["type"] == "TRANSFER":
                print(f"{tag} -> {B}{M}{body['decision']}{R}  15000 Taka to a never-paid payee")
                print(json.dumps(body, indent=2))
            else:
                print(f"{tag} -> {body.get('decision')}")


if __name__ == "__main__":
    compile_demo() if sys.argv[1] == "compile" else decide_demo(sys.argv[2])
