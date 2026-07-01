# AI2-THOR 기반 멀티로봇 협력 & LLM 작업 할당

AI2-THOR 시뮬레이션 환경에서 다중 로봇의 협력과 LLM 기반 작업 할당을 구현한 프로젝트입니다.
2026 여름 개별연구 (CSC 현장실습 - 지능형 사물인터넷 기술 개발) 중간 발표 결과물입니다.

## 시나리오

### 1. 규칙 기반 멀티로봇 협력 — `cooperation.py`
로봇 2대가 역할을 분담해 물체(Pillow)를 목표 지점(DiningTable)으로 옮깁니다.
- **로봇 0 (정보 담당):** 씬 탐색 → 물체 위치 파악 → 좌표 전달
- **로봇 1 (실행 담당):** 좌표 수신 → 물체 집기 → 목표 지점에 놓기

### 2. LLM 기반 동적 작업 할당 — `llm_allocation.py`
로봇 4대(탐색 1 + 실행 3)와 물체 3개(Pillow, Bowl, Vase)를 두고,
로컬 LLM(ollama llama3)이 이동거리를 최소화하는 할당을 JSON으로 반환합니다.
LLM 응답 파싱 실패 시 유클리드 거리 기반 그리디 알고리즘으로 자동 전환됩니다.

## 실행 환경
- WSL2 Ubuntu
- conda 가상환경 (Python 3.9)
- ai2thor
- ollama (llama3) — 로컬 LLM 실행

## 실행 방법
```bash
python cooperation.py       # 시나리오 1
python llm_allocation.py    # 시나리오 2 (ollama llama3 실행 필요)
```
