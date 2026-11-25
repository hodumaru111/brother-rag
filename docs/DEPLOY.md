# Runner VM 현황과 A·B 작업지시서

OCI VM의 Runner API는 HTTPS로 응답하며 현재 `smoke` 설정으로 모든 질문을 거부한다. OpenAI 키는 서비스에 반영됐다. A는 검증한 v0 청크를 B에게 전달하고, B는 같은 청크로 만든 Vector 색인과 검색기를 C에게 전달한다. C는 이를 VM에 배포하고 공개 DEV 질문으로 실제 RAG 답변을 확인한다. 배포 및 제출 절차는 [API 계약](API.md), 자료 취급은 [발제문 매핑 §8](BRIEF.md), 모듈 경계는 [기술 계약](TECHNICAL_CONTRACT.md)을 따른다.

## 1. 확인한 상태 · 2026-11-23 KST

| 항목 | 상태 | 확인 근거 |
|---|---|---|
| OCI 인스턴스 | 도쿄 리전 `VM.Standard.E2.1.Micro`(x86_64). 이전 ARM A1 생성은 리전 용량 부족으로 실패 | C 작업 기록 |
| SSH·기본 환경 | SSH 접속 성공. Ubuntu 24.04.5 LTS, Python 3.12.3, RAM 952MiB, 루트 디스크 45G 중 약 42G 여유. **스왑 2GB 추가(11/23)** | 읽기 전용 SSH로 재확인 |
| 서비스·HTTPS | **11/23 구성 완료.** systemd `brag-agent`(`127.0.0.1:8001`, 재부팅 시 자동 시작) + Caddy https(Let's Encrypt 자동 인증서). OCI 보안 목록·VM iptables 에 TCP 80/443 허용 | 외부망에서 `/health` 200, `/agent/invoke` 200(규격 형식·`usage` 포함) 확인. 주소에 `/` 를 붙여도 리다이렉트 없음. Portal Preflight 는 11/23 09:00 이후 실행 |
| 실행 코드·데이터 | VM이 보고한 커밋은 `6f51ba8`, 설정은 `smoke`. 기본 배포 경로에 `chunks.jsonl`과 `index_meta.json`이 없음 | VM 내부 `/health`에서 HTTP 200과 `status=ok` 확인. 두 파일의 존재 여부를 별도로 점검 |
| OpenAI 키 | `/etc/brag/env`에 설정. 소유자 `root:root`, 권한 `0600` | 재시작 후 `brag-agent`가 `active`이고 실행 프로세스에 `OPENAI_API_KEY`가 전달된 것을 확인. 실제 OpenAI 호출을 통한 인증은 미검증 |
| GitHub | 검색기 연결 [#40](https://github.com/hodumaru111/brother-rag/pull/40), VM 배포 구성 [#55](https://github.com/hodumaru111/brother-rag/pull/55), Vector·Hybrid 검색기 [#56](https://github.com/hodumaru111/brother-rag/pull/56) 병합 완료 | 점검 당시 원격 `main`은 `0f40b2a`. 위 실행 커밋은 VM `/health` 기준 |

VM SSH 주소·접속 키와 제출 Endpoint 주소는 C가 관리한다(저장소에 적지 않는다). A와 B의 첫 인수인계는 각자 로컬에서 완료할 수 있다.

인수인계 기록에 생성 명령과 해시를 남긴다. 배포 시점에는 원격 `main`에서 선택한 커밋의 전체 SHA를 기록하고, 배포 후 `/health`의 실행 SHA·설정과 대조한다.

## 2. A → B · 청크와 검증 결과 전달

먼저 A와 B가 색인 입력으로 쓸 청크 버전 하나를 **생성 커밋의 전체 SHA + 청크 파일 SHA-256**으로 고정한다.

| 버전 | 구분 | 확인 상태 |
|---|---|---|
| #24 v0 | `main`에 반영된 페이지 청킹 기준선. `section` 없음 | 선택한 생성 커밋으로 재생성하고 파일 해시를 기록 |
| #29 v0 + 목차 | `section` 포함 페이지 청크 1,099개. #24와 파일을 혼용하지 않음 | A가 로컬에서 생성·검증한 파일 SHA-256 `9b779d80cc5e25d745df32773be1270665ba13f38bc04a7fcc6be23b8953b0fe`. A가 실제 생성 커밋을 수령 기록에 함께 기재 |

1. 선택한 생성 커밋에서 공식 PDF 두 개를 manifest의 SHA-256과 페이지 수로 대조한다. `ingest` 의존성이 설치된 팀 기준 Python 3.12 환경을 사용한다. `make ingest`를 실행하기 전에 [#36](https://github.com/hodumaru111/brother-rag/issues/36)의 수정이 해당 커밋에 들어 있는지 확인한다. 수정 전 `main`의 #24 기준선은 저장소 루트에서 다음과 같이 생성한다. #29를 선택했다면 그 커밋의 CLI와 검증기를 쓴다.

   ```bash
   python -m brag.ingest.pipeline --manifest data/manifest.json --raw-dir data/raw --output data/processed/chunks.jsonl
   python scripts/validate_jsonl.py --type chunk data/processed/chunks.jsonl
   sha256sum data/processed/chunks.jsonl
   ```

2. **A 준비 완료:** 문서별 잉크젯 466개·레이저 633개(총 1,099개), 빈 페이지·추출 누락, ID 유일성, PDF 기준 페이지 번호, 출처·버전·모델 태그를 검증한다. 생성 커밋, 명령, 문서별 개수, 파일 해시와 검증 결과를 PR 또는 이슈에 기록한다. A는 #29의 로컬 생성·검증까지 확인했다.
3. **B 수령 완료:** 허용된 팀 공유 경로로 파일을 전달한다. A는 전달 경로를 팀 내부에 알리고, B는 수령한 파일에서 SHA-256을 재계산해 일치 여부와 색인 입력 해시를 기록한다. 수령 확인, 색인 생성, VM 반영은 A의 로컬 준비와 별개이며 점검 시점에 완료가 확인되지 않았다.
4. 문서 단위 `applicable_models`는 검색기 연결용이다. [#34 초안](https://github.com/hodumaru111/brother-rag/pull/34)의 비대상 모델 전용 후보 24개 절·37쪽은 일부 표본만 원문 확인됐다. A가 공통 절과 구분해 검수하고 B·C에게 제외·공통·보류 판정을 공유한다. 검수 전에는 후보를 일괄 삭제하거나 v0 색인을 공식 평가용으로 올리지 않는다.

평가셋을 사용할 수 있게 되면 #29의 인수인계 검증기로 정답 근거 페이지와 모델 일치를 확인한다. C가 API를 연결하면 A가 공개 DEV 질문의 근거 페이지를 독립 검수한다.

## 3. B → C · Vector 색인과 실제 검색기 전달

1. A가 파일을 넘기기 전에는 합성 `Chunk`로 색인 생성·로딩과 `Retriever.search(query, models, top_k)`를 구현한다. 대상 모델 교집합으로 필터하고, `models=[]`일 때만 필터 없이 검색한다. 반환값은 순위·점수·ID·문서·페이지의 `RetrievalHit`이다. Hybrid와 Re-ranking 비교는 Vector 연결을 검증한 뒤 진행한다.
2. A가 넘긴 청크 SHA-256과 수령 파일 해시가 일치한 뒤 팀 설정의 `text-embedding-3-small`로 색인을 생성한다. `index_meta.json`에 청크 해시, 모델명, 벡터 차원, 청크 수를 기록한다. C에는 검색기와 함께 색인 입력과 동일한 `ChunkStore` 파일, 두 파일의 해시, 설정·의존성·생성 및 로딩 명령을 전달한다. 청크 해시가 바뀌면 다시 색인한다.
3. Linux x86_64·Python 3.12에서 시작과 검색 시 최대 메모리·지연을 측정한다. 약 1GB인 VM에는 우선 NumPy Vector 검색과 필요한 경우 BM25만으로 첫 구성을 검증한다. 로컬에서 색인을 만들고 VM에는 검증된 청크·색인 조합을 전달하는 방식도 검토한다.
4. 첫 Vector 연결을 확인한 뒤 B·C가 요청별 단계 결과 전달 계약을 맞춘다. `PipelineResult.retrieval`에 단계를 남기고, API는 최종 단계에서 근거를 구성하게 한다.

**완료 증빙:** 코드 PR, 재현 명령, 청크·색인 SHA-256, 모델과 차원, 모델 필터 테스트, 공개 평가셋 확보 후 Hit@5(분모 포함)와 검색 지연을 남긴다. 색인 파일은 허용된 경로로 C에게 전달한다.

**팀 DEV 30문항 해석:** A 검증에서 T-021 각주 귀속 수정, T-023 등 추가 확인, 사양 부록에 집중된 정답 근거가 후속 과제로 남았다. 정답 페이지 교차 검수와 대체 근거 보강 전까지 Hit@5는 연결 기준선으로만 쓰고 검색 전략의 우열 판정은 보류한다.

## 4. C · VM 배포와 공식 제출 전 점검

1. Ubuntu에 Python 3.12 가상환경과 필요한 의존성을 준비한다. 검증된 검색기와 API 코드를 `main`에 반영한 뒤 배포 후보 SHA를 고정한다. 수업 정책과 이용 조건이 허용하면 A·B 산출물을 VM으로 옮기고 체크섬을 다시 대조한다. 메모리 측정 이후 스왑 필요 여부를 판단한다.
2. 앱 서비스는 systemd로 실행하고 `127.0.0.1:8001`에 바인딩한다. Caddy가 HTTPS를 받아 앱으로 전달하도록 구성한다. OCI 인바운드와 VM 방화벽에서 HTTPS 및 인증서 발급에 필요한 포트만 열고, SSH는 관리자 접속 범위로 제한한다. OpenAI 키는 서버의 보호된 서비스 환경 파일을 통해 주입한다. Runner의 평가 엔드포인트는 [API 계약](API.md)에 따라 별도 인증 없이 호출 가능해야 한다.
3. VM 내부와 외부망 양쪽에서 `/health`를 확인하고, 공개 DEV 질문으로 `/agent/invoke`의 근거·거부 동작을 검증한다. 공개 DEV 10문항의 60초 제한, `usage`의 공식 모델명과 실측 토큰 합계, 실행 SHA·설정·색인 일치까지 확인한 뒤 Portal Preflight를 실행한다. 11/23 첫 제출 전에 A의 최소 적용 범위 검수, B·C 실제 연결, Preflight 결과를 함께 보고 제출 가능 여부를 결정한다. 미완료라면 공식 제출을 보류한다. 점수 반영 기준과 재실행 시점은 최신 운영 공지·Portal을 확인하고, 최종 제출 절차는 [API 계약](API.md)을 따른다.
4. 제출 전에 실패하면 Portal 제출을 보류하고 실패 단계를 C가 기록한다. 이전에 검증한 배포가 있으면 코드 SHA·설정·청크·색인을 같은 조합으로 되돌려 다시 점검한다. 제출한 뒤에는 평가가 끝날 때까지 해당 조합과 엔드포인트를 유지한다.

### 4-1. 구성 파일과 명령 (11/23 구성)
| 파일 | 용도 |
|---|---|
| `deploy/setup_vm.sh` | VM 최초 설정(스왑·패키지·venv·systemd·iptables 80/443·Caddy). VM 의 `/opt/brag` 에서 `BRAG_DOMAIN=<주소> bash deploy/setup_vm.sh`. 여러 번 실행해도 안전 |
| `deploy/brag-agent.service` | systemd 유닛. 실행 config 는 `/etc/brag/brag.conf` 의 `BRAG_CONFIG`, 비밀 값은 `/etc/brag/env`(권한 600) |
| `deploy/Caddyfile` | https 역방향 프록시 템플릿 (`__BRAG_DOMAIN__` 치환) |
| `scripts/deploy_vm.sh` | 로컬에서 `BRAG_VM_HOST=ubuntu@<VM IP> scripts/deploy_vm.sh [origin/main]` — git bundle 로 커밋을 옮기고 의존성 설치·재시작·`/health` 확인 |
| `scripts/add_vm_key.sh` | C 가 팀원 SSH 공개키를 VM 에 등록·삭제·조회 (§4-2) |
| `/etc/brag/brag.conf` (VM) | `BRAG_CONFIG`(실행 설정)와 `BRAG_EXTRAS`(설치할 pyproject extra, 기본 `api,generate`). 두 스크립트가 이 값으로 `pip install -e ".[...]"` 한다 |
| `scripts/sync_vm_data.sh` | 로컬에서 `BRAG_VM_HOST=ubuntu@<VM IP> scripts/sync_vm_data.sh` — `data/processed/chunks.jsonl`·`data/index/` 를 VM 임시 폴더로 옮기고 `scripts/verify_vm_data.py` 로 대조한 뒤 통과할 때만 교체·재시작. 실패하면 기존 데이터 유지, 교체 전 데이터는 `*.prev` |

- **운영자 설정**: 클라우드 보안 목록 80/443 허용과 VM 서비스 키 주입을 완료했다. Portal의 Agent 설정·사전 테스트·공식 제출은 별도로 진행한다.
- **실제 RAG 설정으로 전환하는 순서**
  1. VM `/etc/brag/brag.conf`에 `BRAG_EXTRAS=api,generate,retrieve`를 넣고 `scripts/deploy_vm.sh origin/main`으로 배포한다. `retrieve` 그룹은 `kiwipiepy`와 `rank-bm25`를 설치한다.
  2. **반입 전 확인**: 운영 공지·수업 자료 이용 규칙에서 팀 VM 내부 보관이 허용되는지 확인하고 팀(A·B·C) 승인을 받는다. VM 에는 추론에 필요한 청크·색인만 SSH 로 옮기고 **PDF 원본은 옮기지 않는다**(서버는 청크·색인과 커밋된 `data/manifest.json` 만 읽는다). 청크를 다시 만들거나 해시가 바뀌면 이전 색인을 쓰지 않고 B가 다시 색인한다.
  3. `scripts/sync_vm_data.sh` 로 청크·색인을 옮긴다. VM에서 다시 계산한 청크 SHA-256 = 로컬 값(A 인수인계 `9b779d80…`) = `index_meta.json` 의 `chunks_sha256`, `embedding_model` = `text-embedding-3-small`, `ChunkStore` 로딩을 자동으로 대조한다. 서비스 재시작 뒤에는 설정의 `data.chunks`·`data.index_dir`(서비스가 실제로 읽는 파일)를 한 번 더 대조하고 서비스 메모리를 출력한다. 색인 파일(`vector_batch_*` 등) 누락은 B 검색기 로더가 시작 시 오류로 멈추게 하는 것으로 B와 맞춘다(목록·개수를 `index_meta.json` 에 남기면 대조 스크립트에도 추가).
  4. `BRAG_CONFIG` 를 rag 설정으로 바꾸고 `sudo systemctl restart brag-agent`. 시작 시 메모리(`systemctl status brag-agent` 의 Memory)와 공개 DEV 질의 지연을 기록한다.
- **제출 직전**: 원격 `main` 전체 SHA = VM `/health` 의 `git_sha` 인지, `config_name` 이 의도한 설정인지 확인한다.

### 4-2. 팀원 VM 접속 설정 (A·B 선택)
VM 에서 직접 확인(메모리·지연, 로그 상태)하거나 배포 스크립트를 돌려야 하는 팀원만 설정한다. 각자 자기 키를 만들고 **공개키(`.pub`)만** C 에게 보낸다. 개인키와 VM 주소는 저장소·채팅방 공개 글·PR 에 올리지 않는다.

1. **팀원: 키 만들기** (PowerShell·Git Bash 공통). 이미 `~/.ssh/brag_oci` 가 있으면 건너뛴다.
   ```powershell
   New-Item -ItemType Directory -Force "$HOME/.ssh"   # Git Bash 는 mkdir -p ~/.ssh
   ssh-keygen -t ed25519 -f "$HOME/.ssh/brag_oci" -C "<이름>"
   ```
   만들어진 `~/.ssh/brag_oci.pub` 한 파일만 C 에게 개인 메시지로 보낸다.
2. **C: 공개키 등록** (로컬 저장소 루트, C 의 `.env` 사용). 등록한 뒤 VM 주소를 팀원에게 개인 메시지로 알려 준다.
   ```bash
   bash scripts/add_vm_key.sh <받은 파일.pub> <이름>   # 예: yejin, seohyun
   bash scripts/add_vm_key.sh --list                    # 등록 확인 (종류·이름만 출력)
   ```
3. **팀원: `.env` 설정**. `.env.example`의 두 줄을 `.env`에 채운다. 값만 따옴표 없이 적고 주석은 별도 줄에 쓴다. VM 스크립트는 셸 환경 변수, `.env` 순으로 접속 값을 읽는다.
   ```
   BRAG_VM_HOST=ubuntu@<C 가 알려 준 IP>
   BRAG_VM_KEY=~/.ssh/brag_oci
   ```
4. **팀원: 확인**. `python scripts/doctor.py` 에서 `BRAG_VM_HOST`·`BRAG_VM_KEY` 가 ✅ 인지 본 뒤 접속해 본다.
   ```powershell
   ssh -i ~/.ssh/brag_oci ubuntu@<IP> "curl -s localhost:8001/health"
   ```

**접속 규칙**
- `ubuntu`는 OpenAI 키와 VM 자료에 접근할 수 있는 sudo 계정이다. C가 업무에 접속이 필요한 팀원에게만 공개키를 등록한다. 개인키는 각자 PC에 보관한다.
- 점검은 `/health`, 서비스 상태, 메모리·지연 등 필요한 정보로 한정한다. 이 범위는 팀 운영 규칙이며 계정에는 sudo 권한이 있다. 장애 대응에 로그가 필요하면 C와 확인 범위를 정하고, 비밀 정보와 비공개 평가 질문·답변 원문은 공유하거나 질문별 튜닝에 사용하지 않는다. 오류·타임아웃 원인, 호출별 usage·토큰·`request_id`·모델명·호출 시각 같은 스키마 필드 확인은 토큰 효율 평가(Day-3)의 감사·분석을 위해 허용한다(C 와 범위 협의).
- 배포(`deploy_vm.sh`)·데이터 교체(`sync_vm_data.sh`)·설정(`/etc/brag/*`) 변경은 C와 합의한 뒤 진행한다. 평가 중에는 제출한 버전과 설정을 유지한다.
- 평가가 끝나거나 팀원의 접근이 더 필요 없으면 C가 `bash scripts/add_vm_key.sh --remove <이름>`으로 권한을 회수하고 `--list`로 확인한다.

### 4-3. 공식 자료 반입과 평가 종료 정리

- 운영진 11/23 안내에 따라 모든 참가팀은 공식 평가에 외부 클라우드 VM을 사용할 수 있다. 별도 클라우드 승인 절차 없이 HTTPS Endpoint, Team Agent API v2, Preflight PASS, 공식 모델·평가 정책을 충족한다. Endpoint나 인증 설정이 바뀌면 Preflight를 다시 실행한다.
- VM 접속 권한과 자료 반입은 따로 확인한다. A·B·C는 팀이 Brother 공식 URL에서 직접 받은 자료와 그 이용 조건을 확인하고 반입 범위와 시점을 합의한다. 대회 교육·평가에 필요한 청크와 색인만 VM에 복사하고, 접근을 승인된 팀원으로 제한한다. 공개 저장소나 다운로드 경로에 올리지 않고 대회 외 용도로 재사용하지 않는다. 운영진 안내는 대회 내 사용 범위이며 Brother 자료의 이용 조건도 적용된다.
- 반입 시 청크 SHA-256을 §2의 A 인계본 및 B 색인 메타데이터와 대조한다. 실제 검색기가 색인을 로드한 뒤 공개 DEV 질문으로 답변·인용·`usage`를 확인한다. VM의 `smoke` 점검과 합성 자료로 확인한 OpenAI 호출은 배포 전 점검 기록으로 남긴다.
- 평가 종료 후 C가 팀원 접근을 회수하고 VM의 청크·벡터 색인, 이전 배포본(`*.prev`), 백업·스냅샷을 정리한다. 해당 자료를 저장한 클라우드 디스크·객체 스토리지·DB도 확인해 잔존 사본을 삭제한다.

### 4-4. 새 공식 PDF 추가 (`make add-doc` → PR → `make release-data`)

운영진이 새 PDF를 공지하면 아래 순서로 넣는다. Day-2 QSG 2종을 손으로 넣은 절차(#76)를 스크립트로 묶은 것이다. 같은 결과(청크 1,108개, 기존 벡터 1,099개 재사용)가 나오는 것을 종단 검증했다.

1. **추가 (A 또는 C, 로컬 브랜치)**
   ```bash
   make add-doc PDF=<내려받은 PDF> SHA=<공지 SHA-256> PAGES=<공지 쪽수> URL=<공식 출처 URL> [ARGS="--dry-run"]
   ```
   - 하는 일: 원본 SHA·쪽수 대조 → `data/raw` 복사 → manifest 항목 → `api.document_ids` → 청킹 → 증분 색인 → `verify_handoff`·`verify_vm_data` → PR 본문 초안 출력.
   - 응답 문서 ID는 공지 규칙대로 파일명에서 `.pdf`를 뺀 값이다. 내부 ID는 `--doc-id`로 정할 수 있다.
   - **모델 태그:** 표지에서 확인된 대상 모델만 붙인다. 표지에 그 계열 대상 모델이 없으면 멈춘다. A가 원문으로 확인한 경우에만 `--models`로 지정한다.
   - **기존 청크 불변:** 새 청크 파일이 기존 파일로 시작하는지 바이트 단위로 확인한다.
   - **증분 색인:** 바뀌지 않은 청크 벡터를 재사용하고 새 청크만 임베딩한다 (`build_index --reuse-index`).
   - **실패 시:** manifest·설정·청크·색인과 직전 `.prev` 백업을 실행 전 상태로 되돌린다. 이전 실행이 남긴 폴더는 건드리지 않는다.
   - 이전 산출물은 `data/index.prev`·`data/processed/chunks.prev.jsonl`에 남는다. 둘 다 Git 차단 대상이다.
   - `--models 'A,B' --models-evidence 'p<쪽>: <사유>'`: 표지에 대상 모델이 없거나 표지와 다르게 태깅해야 할 때만 쓴다. A가 원문으로 확인한 근거를 manifest note와 PR에 남기고, 표지보다 넓히거나 좁힌 모델을 PR에서 따로 검수한다.
   - `--collected-at <승인된 값>`: 같은 원문을 다시 등록할 때 승인된 manifest의 `collected_at`을 그대로 써서 청크 SHA를 재현한다. 기본값은 로컬 파일 수정 시각이다. PR 초안에 청크 SHA와 색인 메타 SHA를 함께 적는다.
   - `--skip-index`: 색인을 B가 따로 만들 때 쓴다. 활성 청크와 색인이 서로 다른 세대가 되어 `release-data`가 배포를 막는다. 기존 `.prev` 쌍은 건드리지 않는다.
   - 증분 색인이 실패하면 임시 폴더째 지워진다. 다시 실행하면 새 청크만 다시 임베딩하므로 비용 문제는 없다. 본문이 같은데 재사용하지 못한 청크가 있으면 경고를 출력한다. 색인 메타의 `reused_from_chunks_sha256`에 재사용 원본 청크 SHA가 남는다.
   - **범위:** add-doc은 기존 청크를 바꾸지 않고 새 문서를 뒤에 붙이는 작업만 한다. 기존 청크 본문을 바꾸는 작업(#91 기호 보정, Trial v3 구조화 청킹 등)은 별도 데이터 릴리스 단위로 검증한다. 그 경우에도 색인은 `build_index --reuse-index`로 바뀐 청크만 다시 임베딩할 수 있다.
   - 자동 A 검수 목록은 **후보 플래그**다. 원문의 절별 모델 조건·그림·각주·기호 검수를 대체하지 않는다.
2. **PR (A·B 승인)** — 커밋 대상은 `data/manifest.json`, `configs/base.yaml`, `docs/API.md` 문서 ID 표뿐이다. 출력된 **A 검수 목록**을 PR에 붙인다.
   - 표지의 범위 밖 모델
   - 쪽마다 다른 모델 조건
   - 기호 추출 의심 (▲가 `a`로 바뀜, "또는 을 눌러"처럼 기호 누락)
3. **VM 반영 (머지 후 C)** — 공식 채점 중에는 하지 않는다. (2026-11-24 18:49 공지: 평가가 끝날 때까지 Agent 서버 종료·재시작·배포 금지. 접수된 모든 제출의 평가가 끝난 것을 확인하기 전에는 이 단계를 시작하지 않는다.)
   ```bash
   make release-data [REF=origin/main]
   ```
   - 로컬 manifest·설정이 REF와 같은지, 로컬 청크·색인이 맞는지 먼저 확인한다. 맞지 않으면 VM을 건드리지 않는다.
   - 그다음 **코드·manifest 배포 → 청크·색인 동기화 → `/health` git_sha·청크 해시 대조** 순서로 진행한다. 순서가 바뀌면 서버가 새 청크를 등록되지 않은 문서로 보고 시작을 거부한다.
   - 실행 설정(`BRAG_CONFIG`)은 바꾸지 않는다. 반영 후 새 문서 관련 질문 몇 개를 공개 주소로 확인하고, Portal Preflight에서 SHA를 대조한다.

**공유 범위:** PR에는 명령, 커밋, 해시, 집계, 판정만 기록한다. PDF·청크·색인·키와 비공개 평가 질문·응답은 Git이나 보고서에 넣지 않는다.

## 팀 VM의 공식 평가 문답 보관

평가·제출이 진행 중이지 않을 때 해당 코드가 포함된 `main`을 배포한다. 서비스 사용자로만 접근 가능한 VM 경로를 만든 뒤 `/etc/brag/brag.conf`에 `BRAG_RUNNER_ARCHIVE_DIR=/var/lib/brag/runner-private`를 추가하고 서비스를 재시작한다.

```bash
sudo install -d -m 0700 -o ubuntu -g ubuntu /var/lib/brag/runner-private
sudoedit /etc/brag/brag.conf
sudo systemctl restart brag-agent
```

설정 후 `/health`로 서비스와 배포 SHA를 확인한다. 유효한 `r-…` 요청은 KST 수신일 기준 `날짜.jsonl`(권한 `0600`)에 요청 ID·수신 시각·질문·실제 API 응답을 한 줄씩 기록한다. `r-local-check…`, `pf-…`, `codex-…`는 제외한다. 현재 Endpoint에서는 클라이언트도 이 형식의 ID를 보낼 수 있으므로 보관 파일은 Runner 후보 기록으로 취급한다. `request_id`와 시각으로 서버 저널 및 팀이 확인한 공식 실행 시간대를 대조한다. 시간대가 겹치는 요청의 출처는 이 대조만으로 확정할 수 없다.

전체 일자별 파일의 최대 합계는 기본 64 MiB다. 운영 VM 단일 워커에서 `BRAG_RUNNER_ARCHIVE_MAX_BYTES`(양의 정수, 바이트)로 조정할 수 있다. 한도를 넘긴 새 기록은 보관 실패로 남기고 기존 파일과 API 응답을 유지한다. 저널에서 `runner_archive_error`의 오류 유형을 확인한다. 잘못된 설정으로 보관이 비활성화되면 `runner_archive_disabled`가 남는다. 저널의 `latency_ms`는 파이프라인 기준이며 저장 시간은 HTTP 왕복 지연에 포함된다.

보관 디렉터리는 서비스 사용자와 승인된 운영 담당자만 접근한다. 공식 평가 결과 확인과 이의 처리에 필요한 기간 동안 보관하고, 마무리 후 7일 이내에 C 담당자가 기능을 끄고 VM 원본과 관련 백업·스냅샷 사본을 확인해 삭제한다. 디렉터리는 정기 백업 대상에서 제외한다. 원문은 VM에서 확인하며 Git·보고서·메신저·회귀셋으로 옮기지 않는다.
