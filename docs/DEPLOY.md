# Runner API 배포 (Oracle Cloud VM) — 역할 C

주최측 Runner 가 호출하는 Agent API 서버(`docs/API.md`)를 올릴 서버의 현황과 설정 절차.
규칙(주소·고정 버전·서버 유지·Secret·자료 보호)은 `docs/API.md` §배포·운영 규칙이 우선한다.

## 1. 왜 VM 인가
- 노트북 서버는 Wi-Fi 재접속·장소 이동마다 IP 가 바뀌어 Portal Endpoint 를 다시 등록하고 Preflight 를 다시 받아야 하며, 공지대로 Wi-Fi/VLAN 에서 PC 간 접속이 막힐 수 있다. Final(11/30) 3시간 동안 노트북을 켜 두는 것도 위험하다.
- 공식 모델 공지(11/22)로 생성(`gpt-6-luna`)·임베딩(`text-embedding-3-small`)을 모두 OpenAI API 로 부르므로, 서버는 계산이 거의 없어 무료 소형 VM 으로 충분하다 (청크 1,099개 × 1,536차원 색인 ≈ 7MB).

## 2. 현재 상태 (2026-11-22)
| 항목 | 값 |
|---|---|
| 클라우드 | Oracle Cloud Infrastructure, Always Free (Free Trial 계정) |
| 리전 | Japan East (Tokyo) `ap-tokyo-1` — 계정 홈 리전, 무료 자원은 홈 리전에서만 |
| 인스턴스 | `brag-agent` |
| 사양 | `VM.Standard.E2.1.Micro` (Always Free) · x86_64 · 1 OCPU(버스트) · 메모리 1GB · 부트 볼륨 약 47GB |
| OS | Ubuntu 24.04 LTS (기본 Python 3.12 = 팀 기준 버전) |
| 공인 IP | `161.33.199.127` (Ephemeral — 인스턴스를 지우거나 IP 를 해제하지 않으면 유지) |
| 네트워크 | 새 VCN·공개 서브넷 `10.0.0.0/24`, 인터넷 게이트웨이 있음 |
| 접속 | SSH 키 인증만 (`ubuntu` 사용자). 키는 C 의 PC 에만 있음 — 저장소·채팅에 올리지 않는다 |

- 처음에는 `VM.Standard.A1.Flex`(ARM, 무료 4 OCPU/24GB)로 만들려 했으나 도쿄 리전에 무료 용량이 없어(`Out of capacity`) 두 번 실패해 E2.1.Micro 로 만들었다. 메모리가 빠듯해지면 A1 을 다시 시도한다.
- 접속 확인: SSH 로 `x86_64`, `Ubuntu 24.04.5 LTS`, 메모리 952MB, 디스크 45GB(사용 2.1GB) 확인.

## 3. 남은 설정 (C)
- [ ] **스왑 2GB** 추가 (메모리 1GB 보완)
- [ ] **포트 열기 (두 군데 모두)**
  - OCI 보안 목록(VCN 기본 Security List) 인바운드: TCP 80, 443 허용 (22 는 기본 허용)
  - VM 내부 방화벽: Oracle Ubuntu 이미지는 iptables 가 22 외 인바운드를 막으므로 80·443 허용 후 저장
- [ ] **https**: Caddy 로 `https://161-33-199-127.sslip.io` → `127.0.0.1:8001` 역방향 프록시 (인증서 자동 발급). 공지상 외부 주소는 https 필수, 관리용 포트(22 등)는 Endpoint 로 쓰지 않는다
- [ ] **코드·환경**: 저장소 clone(배포용 읽기 전용 접근), `python3 -m venv`, `pip install -e ".[api,generate,retrieve]"` (retrieve 는 B 구현 확정 후)
- [ ] **OpenAI 키**: VM 의 서비스 환경 파일에만 둔다 (`/etc/brag/env`, 권한 600). 저장소·로그·주소에 넣지 않는다
- [ ] **상시 실행**: systemd 서비스로 `python -m brag.app.server --config <배포 config>` (재부팅 후 자동 시작, 실패 시 재시작). 서버는 `127.0.0.1:8001` 에만 바인딩하고 외부는 Caddy 로만
- [ ] **데이터**: A 의 `chunks.jsonl` 과 B 의 색인을 VM 디스크로 복사(scp). 저장소에는 올리지 않는다. 외부 서버에 자료를 두는 것이 수업 정책·이용 조건상 괜찮은지 확인 (`docs/BRIEF.md` §8)
- [ ] **확인**: 다른 망(휴대폰 LTE 등)에서 `/health`, 공개 예시 질문으로 `/agent/invoke` → Portal [Agent 설정]에 https 주소 등록 → [사전 테스트] PASS

## 4. 배포 규칙 (요약, 원문은 `docs/API.md`)
- 제출하는 40자리 커밋 SHA 와 VM 에서 실행 중인 코드·색인이 같아야 한다. 배포할 때마다 SHA·config 를 `docs/DECISIONS.md` 에 기록하고 `/health` 의 `git_sha` 로 확인한다.
- 평가 결과가 나올 때까지(Final 은 11/30 12:30) 서버를 끄거나 코드를 바꾸지 않는다.
- Preflight 는 11/23 09:00, 11/24 09:00 이후 다시 받아야 PASS 가 유지된다 (공지).
- Runner 질문은 비공개 평가 문항 — VM 의 서버 로그에도 질문·답변 원문을 남기지 않는다 (현재 서버 로그는 `request_id`·상태·지연·개수·토큰만).

## 5. 비용
Always Free 범위(E2.1.Micro 최대 2대, 부트 볼륨 합계 200GB 이내)라 요금 없음. 무료 체험이 끝나도 Always Free 자원은 유지된다. OpenAI 호출 비용은 별도 (문항당 약 $0.0003 수준, `configs/base.yaml` 단가 기준).
