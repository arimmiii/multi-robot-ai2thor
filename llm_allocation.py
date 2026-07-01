import os
import re
import json
import requests
import shutil
from ai2thor.controller import Controller
from PIL import Image

OUTPUT_DIR = "llm_allocation_frames"

"""ollama llama3에게 로봇-물건 할당 요청. JSON 딕셔너리 반환."""
def ask_llm_allocation(robot_positions, object_positions):
    prompt = (
        "You are a robot task allocation system. "
        "Assign exactly one object to each robot to minimize total travel distance.\n\n"
        "Robot positions:\n"
        + "\n".join(
            f"- {name}: x={pos['x']:.2f}, z={pos['z']:.2f}"
            for name, pos in robot_positions.items()
        )
        + "\n\nObject positions:\n"
        + "\n".join(
            f"- {name}: x={pos['x']:.2f}, z={pos['z']:.2f}"
            for name, pos in object_positions.items()
        )
        + '\n\nReturn ONLY a JSON object, no explanation. Example:\n'
        '{"robot1": "Pillow", "robot2": "Bowl", "robot3": "Vase"}'
    )

    """ollama /api/generate 엔드포인트로 llama3 호출"""
    resp = requests.post(
        "http://localhost:11434/api/generate",
        json={"model": "llama3", "prompt": prompt, "stream": False},
        timeout=60,
    )
    resp.raise_for_status() #요청 실패시 에러 발생
    raw = resp.json()["response"] 
    print(f"[LLM 원문 응답]\n{raw}\n")

    match = re.search(r"\{[^{}]+\}", raw, re.DOTALL) #raw에서 JSON 블록만 추출
    if not match:
        raise ValueError(f"JSON을 찾을 수 없음: {raw}")
    return json.loads(match.group())

"""LLM 실패 시 유클리드 거리 기반 폴백 할당."""
def distance_based_allocation(robot_positions, object_names, object_positions):
    robots = list(robot_positions.keys())
    objects = list(object_names)
    allocation = {}
    used = set()
    for robot in robots:
        rpos = robot_positions[robot]
        best_obj = min(
            (o for o in objects if o not in used),
            key=lambda o: (
                (rpos["x"] - object_positions[o]["x"]) ** 2
                + (rpos["z"] - object_positions[o]["z"]) ** 2
            ),
        )
        allocation[robot] = best_obj
        used.add(best_obj)
    return allocation


def main():
    shutil.rmtree(OUTPUT_DIR, ignore_errors=True)
    os.makedirs(OUTPUT_DIR)

    frame_count = 0

    def capture(event, label, agent_id=0, topdown=False):
        nonlocal frame_count
        frame = (event.events[0].third_party_camera_frames[0] if topdown
                 else event.events[agent_id].frame)
        path = f"{OUTPUT_DIR}/{frame_count:02d}_{label}.png"
        Image.fromarray(frame).save(path)
        print(f"저장: {path}")
        frame_count += 1

    controller = Controller(scene="FloorPlan201", agentCount=4)

    reachable = controller.step(action="GetReachablePositions").metadata["actionReturn"]

    """ 방의 중심점 계산 """
    xs = [p["x"] for p in reachable]
    zs = [p["z"] for p in reachable]
    cx = (min(xs) + max(xs)) / 2
    cz = (min(zs) + max(zs)) / 2

    """ 방 중심 천장 안쪽에서 수직 내려다보는 탑뷰 카메라 """
    controller.step(
        action="AddThirdPartyCamera",
        position=dict(x=cx, y=2.2, z=cz),   #방 중심 위
        rotation=dict(x=90, y=0, z=0),      #90도 아래로 = 바닥 내려다봄
        fieldOfView=120,
    )

    """ x축 기준 1/6·1/2·5/6 위치로 로봇 1·2·3 분산 배치 """
    reachable.sort(key=lambda p: p["x"])
    total = len(reachable)
    for i, pos in enumerate([reachable[total // 6], reachable[total // 2], reachable[5 * total // 6]], start=1):
        controller.step(action="Teleport", x=pos["x"], y=pos["y"], z=pos["z"], agentId=i)

    """ 초기상태 캡쳐 """
    event = controller.step(action="Pass", agentId=0)
    capture(event, "초기상태_탑뷰", topdown=True)
    for i in range(4):
        capture(event, f"로봇{i}_초기상태", agent_id=i)

    """ ── 로봇 0: 탐색 ────────────────────────────────────────────── """
    print("\n=== [로봇 0] 탐색 시작 ===")
    objects_meta = event.events[0].metadata["objects"]

    def find(obj_type):
        return next((o for o in objects_meta if o["objectType"] == obj_type), None)

    pillow      = find("Pillow")
    bowl        = find("Bowl")
    vase        = find("Vase")
    diningtable = find("DiningTable")

    missing = [name for name, o in [("Pillow", pillow), ("Bowl", bowl),
                                    ("Vase", vase), ("DiningTable", diningtable)] if o is None]
    if missing:
        print(f"오류: 다음 물체를 찾을 수 없음: {missing}")
        controller.stop()
        return

    target_objects = {"Pillow": pillow, "Bowl": bowl, "Vase": vase}
    object_positions = {name: obj["position"] for name, obj in target_objects.items()}

    print("[로봇 0] 발견한 물체:")
    for name, pos in object_positions.items():
        print(f"  {name}: x={pos['x']:.2f}, z={pos['z']:.2f}")

    robot_positions = {
        f"robot{i}": event.events[i].metadata["agent"]["position"]
        for i in range(1, 4)
    }
    print("[로봇 0] 실행 로봇 위치:")
    for name, pos in robot_positions.items():
        print(f"  {name}: x={pos['x']:.2f}, z={pos['z']:.2f}")

    """ ── LLM 할당 요청 ───────────────────────────────────────────── """
    print("\n=== [LLM] ollama llama3에게 할당 요청 중... ===")
    try:
        allocation = ask_llm_allocation(robot_positions, object_positions)
        allocation = {k.lower(): v for k, v in allocation.items()} # 키 정규화: "Robot1" → "robot1"
        print(f"[LLM] 할당 결과: {allocation}")
    except Exception as e:
        print(f"[LLM] 오류: {e}")
        print("[LLM] 거리 기반 폴백 할당 사용")
        allocation = distance_based_allocation(
            robot_positions, target_objects.keys(), object_positions
        )
        print(f"[폴백] 할당 결과: {allocation}")

    # {robot_id: object_name} 형태로 매핑
    robot_assignments = {i: allocation.get(f"robot{i}") for i in range(1, 4)}
    print(f"\n최종 할당: {robot_assignments}")

    dt_pos = diningtable["position"]

    """ ── 로봇 1·2·3: 실행 ────────────────────────────────────────── """
    for robot_id in range(1, 4):
        obj_name = robot_assignments[robot_id]
        if not obj_name or obj_name not in target_objects:
            print(f"[로봇 {robot_id}] 할당된 물건 없음, 스킵")
            continue

        obj = target_objects[obj_name]
        print(f"\n=== [로봇 {robot_id}] {obj_name} 수거 시작 ===")

        # ── STEP 1: 물건을 집을 수 있는 포즈 목록 요청 ────────────────────────────
        # GetInteractablePoses는 해당 objectId를 집을 수 있는 모든 (위치+자세) 조합을 반환.
        # 반환값(poses)은 딕셔너리 리스트이며 각 항목의 필드:
        #   x, y, z   — 에이전트가 서야 할 위치 (이동 가능한 격자 위의 좌표)
        #   rotation  — y축 회전각(도). 0=+z 방향, 90=+x 방향 순으로 시계 방향
        #   horizon   — 수직 시야각(도). 양수=아래, 음수=위를 바라봄 (보통 -30~60)
        #   standing  — True면 선 자세, False면 앉은 자세
        # 이 목록은 ai2thor가 가시성·거리 조건을 이미 검증한 포즈만 담고 있음.
        poses = controller.step(
            action="GetInteractablePoses",
            objectId=obj["objectId"],
            agentId=robot_id,
        ).metadata["actionReturn"]

        # 유효한 포즈가 하나도 없으면 (물건이 막혀 있거나 너무 멀 때) 이 물건은 건너뜀
        if not poses:
            print(f"[로봇 {robot_id}] {obj_name} 접근 가능한 위치 없음, 스킵")
            continue

        # ── STEP 2: 현재 위치에서 가장 가까운 포즈 선택 ───────────────────────────
        # event.events[robot_id].metadata["agent"]["position"] 으로 현재 로봇 위치를 읽음.
        # 각 포즈까지의 XZ 평면 거리²를 계산해 가장 짧은 포즈를 선택.
        # 제곱근을 생략해도 대소 비교 결과는 동일하므로 sqrt 없이 계산 (성능상 유리).
        cur = event.events[robot_id].metadata["agent"]["position"]
        best = min(poses, key=lambda p: (p["x"] - cur["x"])**2 + (p["z"] - cur["z"])**2)

        # ── STEP 3: 선택한 포즈로 순간이동 ────────────────────────────────────────
        # Teleport에 위치(x,y,z) 외에 rotation·horizon·standing을 함께 넘겨야
        # 물건을 실제로 바라보는 자세가 되어 PickupObject가 성공함.
        # rotation은 dict(x=0, y=값, z=0) 형태로 감쌈 (x·z 기울기는 0으로 고정).
        controller.step(
            action="Teleport",
            x=best["x"], y=best["y"], z=best["z"],
            rotation=dict(x=0, y=best["rotation"], z=0),
            horizon=best["horizon"],
            standing=best["standing"],
            agentId=robot_id,
        )
        # Teleport 자체는 프레임을 갱신하지 않으므로 Pass로 최신 event를 받아 캡처에 사용
        event = controller.step(action="Pass", agentId=robot_id)
        capture(event, f"로봇{robot_id}_{obj_name}_이동", agent_id=robot_id)

        # ── STEP 4: 물건 집기 ──────────────────────────────────────────────────
        # GetInteractablePoses가 가시성·거리를 보장하므로 forceAction 없이 집어도 됨.
        # forceAction=True를 쓰면 조건을 무시하고 강제 집기 → 물리 시뮬레이션 불일치 가능성 있음.
        event = controller.step(
            action="PickupObject",
            objectId=obj["objectId"],
            agentId=robot_id,
        )
        capture(event, f"로봇{robot_id}_{obj_name}_집기", agent_id=robot_id)

        # lastActionSuccess가 False면 집기 실패 — errorMessage로 원인 확인 가능
        if not event.events[robot_id].metadata["lastActionSuccess"]:
            err = event.events[robot_id].metadata["errorMessage"]
            print(f"[로봇 {robot_id}] 집기 실패: {err}")
            continue
        print(f"[로봇 {robot_id}] {obj_name} 집기 성공!")

        # ── STEP 5: DiningTable을 놓을 수 있는 포즈 목록 요청 ─────────────────────
        # 물건을 손에 든 상태에서 DiningTable에 접근 가능한 포즈를 다시 탐색.
        # 집기 전에 미리 구하지 않는 이유: 집기 성공 여부를 모른 상태에서는
        # DiningTable 접근 포즈를 구해도 의미가 없기 때문.
        dt_poses = controller.step(
            action="GetInteractablePoses",
            objectId=diningtable["objectId"],
            agentId=robot_id,
        ).metadata["actionReturn"]

        if not dt_poses:
            print(f"[로봇 {robot_id}] DiningTable 접근 가능한 위치 없음, 스킵")
            continue

        # 물건 집기 후 바뀐 현재 위치를 기준으로 DiningTable에서 가장 가까운 포즈 선택
        cur = event.events[robot_id].metadata["agent"]["position"]
        best_dt = min(dt_poses, key=lambda p: (p["x"] - cur["x"])**2 + (p["z"] - cur["z"])**2)

        # ── STEP 6: DiningTable 앞으로 순간이동 ────────────────────────────────
        controller.step(
            action="Teleport",
            x=best_dt["x"], y=best_dt["y"], z=best_dt["z"],
            rotation=dict(x=0, y=best_dt["rotation"], z=0),
            horizon=best_dt["horizon"],
            standing=best_dt["standing"],
            agentId=robot_id,
        )
        event = controller.step(action="Pass", agentId=robot_id)
        capture(event, f"로봇{robot_id}_DiningTable_이동", agent_id=robot_id)

        # ── STEP 7: 물건 내려놓기 ──────────────────────────────────────────────
        # forceAction=True가 필요한 이유:
        #   DiningTable은 기본적으로 식기류(Plate, Cup 등)만 receptacle로 허용함.
        #   Pillow, Vase 같은 비식기 오브젝트는 forceAction 없이는 PutObject가 거부됨.
        event = controller.step(
            action="PutObject",
            objectId=diningtable["objectId"],
            forceAction=True,
            agentId=robot_id,
        )
        if not event.events[robot_id].metadata["lastActionSuccess"]:
            err = event.events[robot_id].metadata["errorMessage"]
            print(f"[로봇 {robot_id}] 내려놓기 실패: {err}")
            continue
        print(f"[로봇 {robot_id}] {obj_name}을 DiningTable에 놓기 성공!")

    # ── 최종 탑뷰 캡처 ─────────────────────────────────────────────────────────
    # 모든 로봇 작업이 끝난 뒤 씬 전체를 위에서 찍어 결과를 확인.
    # agentId=0으로 Pass를 실행해 최신 씬 상태가 반영된 event를 받음.
    event = controller.step(action="Pass", agentId=0)
    capture(event, "최종상태_탑뷰", topdown=True)

    controller.stop()
    print(f"\n=== 완료! {OUTPUT_DIR}/ 에 {frame_count}장 저장됨 ===")


if __name__ == "__main__":
    main()
