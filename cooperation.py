from ai2thor.controller import Controller
from PIL import Image
import shutil

OUTPUT_DIR = "cooperation.gif" 

def main():
    shutil.rmtree(OUTPUT_DIR, ignore_errors=True)
    shutil.os.makedirs(OUTPUT_DIR) #프레임 이미지 저장 폴더 생성

    frame_count = 0

    def capture(event, label, agent_id=0, topdown=False):
        nonlocal frame_count
        """
        topdown=True이면 위에서 내려다보는 third_party_camer 사용
        topdown=False이면 로봇의 1인칭 시점 사용
        """
        frame = (event.events[0].third_party_camera_frames[0] if topdown
                 else event.events[agent_id].frame)
        filename = f"{OUTPUT_DIR}/{frame_count:02d}_{label}.png"
        Image.fromarray(frame).save(filename)
        print(f"저장: {filename}")
        frame_count += 1

    #시뮬레이터 초기화
    controller = Controller(
        scene="FloorPlan201",
        agentCount=2,
        topDownCameraFOV=90,
    )

    #외부 카메라(씬 전체를 위에서 내려다보는 탑뷰 카메라) 추가
    controller.step(action="AddThirdPartyCamera",
        position=dict(x=-2.5, y=5, z=3),
        rotation=dict(x=90, y=0, z=0),
        fieldOfView=120)

    #로봇1 좌표 설정 및 로봇 0,1 초기상태 캡쳐
    controller.step(action="Teleport", x=-0.50, y=0.9, z=0.50, agentId=1)

    event = controller.step(action="Pass", agentId=0)
    capture(event, "로봇0_초기상태", agent_id=0)
    capture(event, "로봇1_초기상태", agent_id=1)

    #로봇0 객체 탐색
    objects = event.events[0].metadata["objects"]
    pillow = next((o for o in objects if o["objectType"] == "Pillow"), None)
    diningtable = next((o for o in objects if o["objectType"] == "DiningTable"), None)
    if not pillow or not diningtable:
        print("오류: Pillow 또는 DiningTable을 찾을 수 없음")
        controller.stop()
        return

    #pillow 위치 로봇0에서 로봇1로 전달 (변수로 좌표 공유)
    pillow_pos = pillow["position"]
    print(f"[로봇 0] Pillow 발견! 위치: x={pillow_pos['x']:.2f}, z={pillow_pos['z']:.2f}")
    print(f"[로봇 0] → 로봇 1한테 위치 전달!")

    print("\n[로봇 1] 위치 정보 수신!")

    #로봇1 pillow 위치로 이동
    event = controller.step(action="Teleport",
        x=pillow_pos["x"], y=0.9, z=pillow_pos["z"] - 1.0, agentId=1)
    capture(event, "로봇1_Pillow위치로이동", agent_id=1)

    #로봇1 pillow 집기
    event = controller.step(action="PickupObject",
        objectId=pillow["objectId"], forceAction=True, agentId=1)
    capture(event, "로봇1_Pillow집기", agent_id=1)

    if not event.events[1].metadata["lastActionSuccess"]:
        print("집기 실패:", event.events[1].metadata["errorMessage"])
        controller.stop()
        return

    print("[로봇 1] Pillow 집기 성공! 🎉")

    #로봇1 DiningTable 이동
    dt_pos = diningtable["position"]
    controller.step(action="Teleport",
        x=dt_pos["x"], y=0.9, z=dt_pos["z"] + 1.5, agentId=1)
    controller.step(action="RotateRight", agentId=1)
    event = controller.step(action="Pass", agentId=1)
    capture(event, "로봇1_DiningTable이동", agent_id=1)

    #로봇1 pillow 내려놓기
    event = controller.step(action="PutObject",
        objectId=diningtable["objectId"], forceAction=True, agentId=1)

    if not event.events[1].metadata["lastActionSuccess"]:
        print("내려놓기 실패:", event.events[1].metadata["errorMessage"])
        controller.stop()
        return

    print("[로봇 1] Pillow을 DiningTable에 놓기 성공! 🎉")
    final_pillow = next((o for o in event.events[1].metadata["objects"]
                         if o["objectType"] == "Pillow"), None)
    p = final_pillow["position"]
    print(f"Pillow 최종 위치: x={p['x']:.2f}, y={p['y']:.2f}, z={p['z']:.2f}")
    print(f"DiningTable 위치: x={dt_pos['x']:.2f}, y={dt_pos['y']:.2f}, z={dt_pos['z']:.2f}")

    #최종 확인 및 탑뷰 캡쳐
    controller.step(action="UpdateThirdPartyCamera",
        position=dict(x=p["x"], y=p["y"] + 1.5, z=p["z"]),
        rotation=dict(x=90, y=0, z=0),
        fieldOfView=60,
        thirdPartyCameraId=0)
    event = controller.step(action="Pass", agentId=1)
    capture(event, "로봇1_DiningTable위Pillow확인", topdown=True)

    controller.stop()
    print(f"\n=== 완료! {OUTPUT_DIR} 폴더에 {frame_count}장 저장됨 ===")


if __name__ == "__main__":
    main()
