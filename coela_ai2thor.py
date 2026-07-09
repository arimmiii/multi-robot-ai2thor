"""
CoELA-style 4-module reproduction on AI2-THOR
두 로봇(Alice, Bob)이 각자 독립적으로 Memory를 유지하며,
매 라운드 Perception(관측) -> Communication(LLM) -> Planning(LLM) -> Execution 을
반복하는 decentralized 협력 루프를 재현한다. 중앙 플래너가 한 번에 전체 계획을
세우는 게 아니라, 매 라운드 각자 llama3에게 물어 스스로 다음 행동 하나를 결정한다.
"""
import os, re, json, shutil, requests
from ai2thor.controller import Controller
from PIL import Image

OUTPUT_DIR = "coela_frames"
SCENE = "FloorPlan201"
TARGET_TYPES = ["Pillow", "Bowl", "Vase"]
AGENT_NAMES = {0: "Alice", 1: "Bob"}
NAME_TO_ID = {v: k for k, v in AGENT_NAMES.items()}
OLLAMA_URL = "http://localhost:11434/api/generate"
MODEL = "llama3"
MAX_ROUNDS = 20

log_lines = []
def log(text):
    print(text); log_lines.append(text)

def ask_llm(prompt, timeout=120, json_mode=False, num_predict=200, temperature=0.2):
    payload = {
        "model": MODEL, "prompt": prompt, "stream": False,
        "keep_alive": "30m",
        "options": {"temperature": temperature, "num_predict": num_predict},
    }
    if json_mode:
        payload["format"] = "json"
    resp = requests.post(OLLAMA_URL, json=payload, timeout=timeout)
    resp.raise_for_status()
    return resp.json()["response"].strip()

def warmup_llm():
    """CPU 추론이라 첫 호출에 모델 로딩(약 40~50초)이 걸림.
    실제 통신/플래닝 호출 전에 미리 한 번 불러서 타임아웃을 방지한다."""
    log("[LLM] 모델 워밍업 중 (최초 1회, 최대 ~60초)...")
    try:
        ask_llm("Say OK.", timeout=120, num_predict=5)
        log("[LLM] 워밍업 완료.")
    except Exception as e:
        log(f"[LLM] 워밍업 실패(계속 진행): {e}")

# ── Communication 모듈: 자기 memory를 바탕으로 teammate에게 짧게 보고 ──
def communicate(name, teammate, status, holding, teammate_last_msg):
    status_lines = "\n".join(f"- {o}: {s}" for o, s in status.items())
    prompt = (
        f"You are {name}, one of two cooperative household robots. Your teammate is {teammate}.\n"
        f"Shared goal: carry every object to the DiningTable (each object needs exactly one robot).\n"
        f"Object status:\n{status_lines}\n"
        f"You are currently holding: {holding or 'nothing'}\n"
        f"{teammate}'s last message to you: \"{teammate_last_msg or '(nothing yet)'}\"\n"
        "In ONE short casual English sentence, tell your teammate what you plan to do next."
    )
    try:
        return ask_llm(prompt, num_predict=40)
    except Exception as e:
        log(f"  [Comm] {name} LLM 실패({e}) -> 무통신")
        return "(no message)"

# ── Planning 모듈: memory(물체 상태 + teammate 메시지) 보고 행동 하나 결정 ──
# 이미 물체를 들고 있을 때는 "goto_table" 아니면 "put" 둘 중 하나뿐인 단순한 상황인데,
# 풀 프롬프트(tie-break 규칙 등 물체 선택 단계에서만 의미있는 지시)를 같이 주면 llama3가
# 헷갈려서 엉뚱한 물체를 새로 찾으려 하는 경향이 있었다. 그래서 이 경우엔 짧고 집중된
# 프롬프트를 쓴다 (여전히 LLM이 스스로 판단하되, 불필요한 잡음만 제거).
def plan_action(name, teammate, status, holding, standing_next_to, teammate_msg):
    if holding:
        at_table = standing_next_to == "DiningTable"
        prompt = (
            f"You are {name}, a household robot. You are currently holding {holding} and must deliver "
            f"it to the DiningTable.\n"
            f"Are you standing next to the DiningTable right now? {'YES' if at_table else 'NO'}.\n"
            + ('Since you are next to the DiningTable, choose "put" to place it down.\n' if at_table else
               'Since you are NOT next to the DiningTable yet, choose "goto_table" to walk there first.\n') +
            "Do not choose any other action — you must finish delivering what you're already holding "
            "before doing anything else.\n"
            'Respond with ONLY JSON: {"action": "put"|"goto_table", "object": null}'
        )
        for attempt in range(2):
            try:
                raw = ask_llm(prompt, json_mode=True, num_predict=30, temperature=0.3)
                m = re.search(r"\{.*\}", raw, re.DOTALL)
                d = json.loads(m.group())
                if d.get("action") in ("put", "goto_table"):
                    return d
            except Exception as e:
                log(f"  [Plan] {name} 파싱 실패(들고있음, 시도 {attempt+1}): {e}")
        log(f"  [Plan] {name} 최종 파싱 실패 -> {'put' if at_table else 'goto_table'}로 강제")
        return {"action": "put" if at_table else "goto_table", "object": None}

    status_lines = "\n".join(f"- {o}: {s}" for o, s in status.items())
    if not holding and standing_next_to and status.get(standing_next_to) == "free":
        state_hint = f'State reminder: you are standing next to {standing_next_to}, which is still free. Choose "pickup" now.'
    else:
        state_hint = ""
    if name == "Alice":
        tie_break = ("Tie-break rule: you are the PRIORITY robot. If you are standing next to a free "
                     "object, go ahead and pick it up this round even if your teammate mentioned "
                     "wanting the same one — do not back off or wait out of politeness.")
    else:
        tie_break = ("Tie-break rule: your teammate Alice has priority. If it sounds like Alice is also "
                     "heading for the same object you were about to target, choose a DIFFERENT free "
                     "object instead this round, rather than waiting or repeating the same plan.")
    prompt = (
        f"You are the decision-making module for {name}, one of two cooperative household robots "
        f"(teammate: {teammate}).\n"
        "Shared goal: carry every object to the DiningTable. Each object needs exactly one robot, "
        "carried exactly once.\n"
        f"Object status:\n{status_lines}\n"
        f"Your state: holding={holding or 'nothing'}, standing_next_to={standing_next_to or 'nothing'}\n"
        f"{teammate} just said: \"{teammate_msg or '(nothing yet)'}\"\n"
        "Choose exactly ONE action for yourself for this round. Rules:\n"
        '- "goto_object": move next to an object to prepare to pick it up. The object\'s status must be "free".\n'
        '- "pickup": pick up the object you are currently standing next to '
        "(standing_next_to must equal it, and you must be holding nothing).\n"
        '- "goto_table": move next to the DiningTable. Only valid if you are holding an object.\n'
        '- "put": place your held object on the DiningTable. Only valid if standing_next_to is '
        "DiningTable and you are holding an object.\n"
        '- "wait": do nothing this round. Only choose this if there is truly no free object left for '
        "you and you are not holding anything to deliver.\n"
        f"{tie_break}\n"
        "Avoid picking an object your teammate is already holding or that is delivered.\n"
        f"{state_hint + chr(10) if state_hint else ''}"
        'Respond with ONLY JSON: {"action": "goto_object|pickup|goto_table|put|wait", '
        '"object": "Pillow"|"Bowl"|"Vase"|null}'
    )
    for attempt in range(2):
        try:
            raw = ask_llm(prompt, json_mode=True, num_predict=60, temperature=0.7)
            m = re.search(r"\{.*\}", raw, re.DOTALL)
            d = json.loads(m.group())
            assert d.get("action") in ("goto_object", "pickup", "goto_table", "put", "wait")
            return d
        except Exception as e:
            log(f"  [Plan] {name} 파싱 실패(시도 {attempt+1}): {e}")
    log(f"  [Plan] {name} 최종 파싱 실패 -> wait")
    return {"action": "wait", "object": None}

# ── Perception: AI2THOR 메타데이터에서 물체 상태(자유/보유/배달완료)를 실측 ──
def refresh_status(event, targets, diningtable):
    inv = {AGENT_NAMES[i]: {o["objectId"] for o in event.events[i].metadata["inventoryObjects"]}
           for i in (0, 1)}
    all_objs = {o["objectId"]: o for o in event.events[0].metadata["objects"]}
    status = {}
    for name, obj in targets.items():
        oid = obj["objectId"]
        cur = all_objs.get(oid, obj)
        parents = cur.get("parentReceptacles") or []
        if diningtable["objectId"] in parents:
            status[name] = "delivered"
        elif oid in inv["Alice"]:
            status[name] = "held:Alice"
        elif oid in inv["Bob"]:
            status[name] = "held:Bob"
        else:
            status[name] = "free"
    return status

def holding_of(name, status):
    for obj, s in status.items():
        if s == f"held:{name}":
            return obj
    return None

def canon_obj(raw, targets):
    """LLM이 대소문자/공백을 살짝 다르게 반환해도 TARGET_TYPES 중 하나로 정규화."""
    if not raw:
        return None
    key = re.sub(r"[^a-z]", "", str(raw).lower())
    for t in targets:
        if t.lower() == key:
            return t
    return None

# ── Execution: 결정된 행동 하나를 실제 AI2THOR API로 수행 ──
# pickup/put/goto_table의 대상 물체는 LLM이 다시 말하게 하지 않고 현재 상태(standing_next_to/holding)로
# 내부적으로 결정한다. goto_object만 LLM이 지정한 object가 필요하다(대소문자 등은 canon_obj로 정규화).
def execute_action(controller, event, rid, name, decision, targets, diningtable, status, mem, capture, round_no):
    action = decision["action"]
    already_holding = holding_of(name, status)

    if action == "wait":
        return event, True, "waited", None

    if action == "goto_object":
        obj = canon_obj(decision.get("object"), targets)
        if already_holding or not obj or status.get(obj) != "free":
            log(f"  [{name}] 무효 행동 goto_object({decision.get('object')}) -> 대기 처리")
            return event, False, "invalid", None
        cur = event.events[rid].metadata["agent"]["position"]
        poses = controller.step(action="GetInteractablePoses",
            objectId=targets[obj]["objectId"], agentId=rid).metadata["actionReturn"]
        if not poses:
            log(f"  [{name}] {obj} 접근 불가"); return event, False, "unreachable", obj
        best = min(poses, key=lambda p: (p["x"]-cur["x"])**2 + (p["z"]-cur["z"])**2)
        controller.step(action="Teleport", x=best["x"], y=best["y"], z=best["z"],
            rotation=dict(x=0, y=best["rotation"], z=0), horizon=best["horizon"],
            standing=best["standing"], agentId=rid)
        event = controller.step(action="Pass", agentId=rid)
        capture(event, f"r{round_no:02d}_{name}_goto_{obj}", agent_id=rid)
        mem["standing_next_to"] = obj
        return event, True, "moved_to_object", obj

    if action == "pickup":
        obj = mem["standing_next_to"]
        if already_holding or not obj or obj not in targets or status.get(obj) != "free":
            log(f"  [{name}] 무효 행동 pickup(standing_next_to={obj}) -> 대기 처리")
            return event, False, "invalid", obj
        event = controller.step(action="PickupObject", objectId=targets[obj]["objectId"], agentId=rid)
        ok = event.events[rid].metadata["lastActionSuccess"]
        capture(event, f"r{round_no:02d}_{name}_pickup_{obj}", agent_id=rid)
        return event, ok, ("picked" if ok else "pickup_failed"), obj

    if action == "goto_table":
        held = holding_of(name, status)
        if not held:
            log(f"  [{name}] 무효 행동 goto_table(들고 있는 물체 없음) -> 대기 처리")
            return event, False, "invalid", None
        cur = event.events[rid].metadata["agent"]["position"]
        poses = controller.step(action="GetInteractablePoses",
            objectId=diningtable["objectId"], agentId=rid).metadata["actionReturn"]
        if not poses:
            log(f"  [{name}] DiningTable 접근 불가"); return event, False, "unreachable", held
        best = min(poses, key=lambda p: (p["x"]-cur["x"])**2 + (p["z"]-cur["z"])**2)
        controller.step(action="Teleport", x=best["x"], y=best["y"], z=best["z"],
            rotation=dict(x=0, y=best["rotation"], z=0), horizon=best["horizon"],
            standing=best["standing"], agentId=rid)
        event = controller.step(action="Pass", agentId=rid)
        capture(event, f"r{round_no:02d}_{name}_gototable_{held}", agent_id=rid)
        mem["standing_next_to"] = "DiningTable"
        return event, True, "moved_to_table", held

    if action == "put":
        held = holding_of(name, status)
        if not held or mem["standing_next_to"] != "DiningTable":
            log(f"  [{name}] 무효 행동 put -> 대기 처리")
            return event, False, "invalid", held
        event = controller.step(action="PutObject", objectId=diningtable["objectId"],
            forceAction=True, agentId=rid)
        ok = event.events[rid].metadata["lastActionSuccess"]
        capture(event, f"r{round_no:02d}_{name}_put_{held}", agent_id=rid)
        return event, ok, ("delivered" if ok else "put_failed"), held

    log(f"  [{name}] 알 수 없는 행동 {action} -> 대기 처리")
    return event, False, "unknown_action", None

def main():
    shutil.rmtree(OUTPUT_DIR, ignore_errors=True); os.makedirs(OUTPUT_DIR)
    warmup_llm()
    fc = 0
    def capture(event, label, agent_id=0, topdown=False):
        nonlocal fc
        frame = (event.events[0].third_party_camera_frames[0] if topdown
                 else event.events[agent_id].frame)
        safe = re.sub(r'[^A-Za-z0-9_]', '_', label)
        Image.fromarray(frame).save(f"{OUTPUT_DIR}/{fc:02d}_{safe}.png")
        print(f"saved: {fc:02d}_{safe}.png"); fc += 1

    controller = Controller(scene=SCENE, agentCount=2)
    reachable = controller.step(action="GetReachablePositions").metadata["actionReturn"]
    xs = [p["x"] for p in reachable]; zs = [p["z"] for p in reachable]
    cx, cz = (min(xs)+max(xs))/2, (min(zs)+max(zs))/2
    controller.step(action="AddThirdPartyCamera",
        position=dict(x=cx, y=2.4, z=cz), rotation=dict(x=90, y=0, z=0), fieldOfView=120)

    reachable.sort(key=lambda p: p["x"])
    left, right = reachable[len(reachable)//6], reachable[5*len(reachable)//6]
    controller.step(action="Teleport", x=left["x"], y=left["y"], z=left["z"], agentId=0)
    controller.step(action="Teleport", x=right["x"], y=right["y"], z=right["z"], agentId=1)

    event = controller.step(action="Pass", agentId=0)
    capture(event, "init_topdown", topdown=True)
    capture(event, "Alice_start", agent_id=0)
    capture(event, "Bob_start", agent_id=1)

    objs = event.events[0].metadata["objects"]
    def find(t): return next((o for o in objs if o["objectType"] == t), None)
    targets = {t: find(t) for t in TARGET_TYPES if find(t)}
    diningtable = find("DiningTable")
    if not targets or not diningtable:
        log("물체/식탁 못 찾음"); controller.stop(); return

    log(f"\n===== [Task] {', '.join(targets)} 를 DiningTable로 배달 (2로봇 분산 협력) =====")

    mem = {"Alice": {"standing_next_to": None}, "Bob": {"standing_next_to": None}}
    inbox = {"Alice": None, "Bob": None}  # 직전 라운드에 teammate가 보낸 메시지

    rounds_log = []
    status = refresh_status(event, targets, diningtable)
    round_no = 0
    while round_no < MAX_ROUNDS and any(s != "delivered" for s in status.values()):
        round_no += 1
        log(f"\n===== Round {round_no} ===== (status={status})")

        # ── Communication (로봇별 독립 LLM 호출) ──
        messages = {}
        for name in ("Alice", "Bob"):
            teammate = "Bob" if name == "Alice" else "Alice"
            holding = holding_of(name, status)
            messages[name] = communicate(name, teammate, status, holding, inbox[name])
            log(f"  [Comm][{name}] {messages[name]}")
        inbox = {"Alice": messages["Bob"], "Bob": messages["Alice"]}

        # ── Planning (로봇별 독립 LLM 호출) ──
        decisions = {}
        for name in ("Alice", "Bob"):
            teammate = "Bob" if name == "Alice" else "Alice"
            holding = holding_of(name, status)
            decisions[name] = plan_action(name, teammate, status, holding,
                                           mem[name]["standing_next_to"], inbox[name])
            log(f"  [Plan][{name}] {decisions[name]}")

        # ── Execution (agentId 0 -> 1 순서, 매 실행 직전 상태를 재확인해 충돌 방지) ──
        round_entry = {"round": round_no, "agents": {}, "object_status": None}
        for rid in (0, 1):
            name = AGENT_NAMES[rid]
            status = refresh_status(event, targets, diningtable)
            event, ok, note, resolved_obj = execute_action(controller, event, rid, name, decisions[name],
                                                             targets, diningtable, status, mem[name],
                                                             capture, round_no)
            round_entry["agents"][name] = {
                "message": messages[name], "action": decisions[name]["action"],
                "object": resolved_obj, "success": ok, "note": note,
            }
            if ok and decisions[name]["action"] == "put":
                log(f"  [{name}] {resolved_obj} -> DiningTable 완료!")

        status = refresh_status(event, targets, diningtable)
        round_entry["object_status"] = dict(status)
        rounds_log.append(round_entry)

    if any(s != "delivered" for s in status.values()):
        log(f"\n[경고] round cap({MAX_ROUNDS}) 도달, 미완료 물체 존재: "
            f"{[o for o,s in status.items() if s != 'delivered']}")
    else:
        log(f"\n===== 모든 물체 배달 완료! (총 {round_no} 라운드) =====")

    capture(event, "final_topdown", topdown=True)
    controller.stop()

    with open(f"{OUTPUT_DIR}/plan_and_log.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(log_lines))
    with open(f"{OUTPUT_DIR}/rounds.json", "w", encoding="utf-8") as f:
        json.dump(rounds_log, f, ensure_ascii=False, indent=2)
    log(f"\n===== 완료! {OUTPUT_DIR}/ 에 {fc}장 + plan_and_log.txt + rounds.json 저장 =====")

if __name__ == "__main__":
    main()
