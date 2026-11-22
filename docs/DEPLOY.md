# Runner VM 현황과 A·B 작업지시서

OCI VM은 생성됐고 SSH로 접속할 수 있다. Runner API는 아직 배포 전이다. **A는 검증한 v0 청크를 B에게 넘기고, B는 같은 청크로 Vector 색인과 검색기를 C에게 넘긴다. C는 이 두 작업과 병행해 VM의 서비스·HTTPS를 준비한다.** 배포 및 제출 절차는 [API 계약](API.md), 자료 취급은 [발제문 매핑 §8](BRIEF.md), 모듈 경계는 [기술 계약](TECHNICAL_CONTRACT.md)을 따른다.

## 1. 확인한 상태 · 2026-11-22 KST

| 항목 | 상태 | 확인 근거 |
|---|---|---|
| OCI 인스턴스 | 도쿄 리전 `VM.Standard.E2.1.Micro`(x86_64). 이전 ARM A1 생성은 리전 용량 부족으로 실패 | C 작업 기록 |
| SSH·기본 환경 | SSH 접속 성공. Ubuntu 24.04.5 LTS, Python 3.12.3, RAM 952MiB, 루트 디스크 45G 중 약 42G 여유, 스왑 없음 | 읽기 전용 SSH로 재확인 |
| 서비스·HTTPS | Caddy와 `brag`/`brag-agent` systemd 유닛 없음. 확인한 포트 중 SSH 22만 리슨, 로컬 8001의 `/health` 응답 없음 | 읽기 전용 SSH로 재확인. OCI 방화벽·외부 HTTPS·Portal Preflight는 아직 검증 전 |
| 코드·데이터 | 확인한 배포 후보 경로(`~/brother-rag`, `/opt/brag`, `/srv/brag`)에서 배포 체크아웃을 찾지 못함. 배포 SHA 및 VM 내 데이터 인수는 미확인 | VM 경로 확인 및 저장소 대조 |
| GitHub | v0 청킹 [#24](https://github.com/hodumaru111/brother-rag/pull/24) 및 `usage` [#35](https://github.com/hodumaru111/brother-rag/pull/35)는 `main` 반영. 목차 청킹·검증기 [#29](https://github.com/hodumaru111/brother-rag/pull/29) 및 API 연결 [#32](https://github.com/hodumaru111/brother-rag/pull/32)는 검토 중. 기준 `main`은 `daaaee8` | 공개 코드 상태. `main`의 `build_index`는 뼈대이고 #32의 기본 실행 경로에도 실제 검색기 주입이 필요함 |

VM SSH 주소와 접속 권한은 C가 관리한다. A와 B의 첫 인수인계는 각자 로컬에서 완료할 수 있다.

## 2. A → B · 청크와 검증 결과 전달

1. 최신 `main`에서 공식 PDF 두 개를 manifest의 SHA-256과 페이지 수로 대조한다. `make ingest`의 `--config` 불일치가 [#36](https://github.com/hodumaru111/brother-rag/issues/36)에서 해결되기 전에는 저장소 루트에서 다음 명령으로 동일한 v0 산출물을 만든다. `ingest` 의존성이 설치된 팀 기준 Python 3.12 환경을 사용한다.

   ```bash
   python -m brag.ingest.pipeline --manifest data/manifest.json --raw-dir data/raw --output data/processed/chunks.jsonl
   python scripts/validate_jsonl.py --type chunk data/processed/chunks.jsonl
   sha256sum data/processed/chunks.jsonl
   ```

2. v0 기준선은 잉크젯 466 + 레이저 633 = 1,099개다. 문서별 개수, 빈 페이지·추출 누락, ID 유일성, PDF 기준 페이지 번호, 출처·버전·모델 태그를 확인한다. #29 버전을 넘길 경우 커밋과 SHA-256을 새로 기록한다. 평가셋을 사용할 수 있게 되면 #29의 인수인계 검증기로 정답 근거 페이지·모델 일치를 추가로 확인한다.
3. 문서 단위 태깅은 검색기 연결용이다. [#34 초안](https://github.com/hodumaru111/brother-rag/pull/34)의 비대상 모델 전용 절 후보를 공통 절과 구분해 검수하고 B·C에게 제외·공통·보류 판정을 공유한다. 검수 전에는 v0 색인을 공식 평가에 사용하지 않는다.

**완료 증빙:** PR 또는 이슈에 생성 커밋, 명령, 청크 SHA-256, 문서별 개수, 검증 결과, 모델 범위 한계를 남긴다. 청크 파일은 허용된 팀 공유 경로로 B에게 전달한다. C가 API를 연결하면 공개 DEV 질문의 근거 페이지를 독립 검수한다.

## 3. B → C · Vector 색인과 실제 검색기 전달

1. A가 파일을 넘기기 전에는 합성 `Chunk`로 색인 생성·로딩과 `Retriever.search(query, models, top_k)`를 구현한다. 대상 모델 교집합으로 필터하고, `models=[]`일 때만 필터 없이 검색한다. 반환값은 순위·점수·ID·문서·페이지의 `RetrievalHit`이다. Hybrid와 Re-ranking 비교는 Vector 연결을 검증한 뒤 진행한다.
2. A가 넘긴 청크 SHA-256을 확인하고 팀 설정의 `text-embedding-3-small`로 실제 색인을 생성한다. `index_meta.json`에 청크 해시, 모델명, 벡터 차원, 청크 수를 기록한다. 동일한 색인과 `ChunkStore`로 조회가 되는지 확인하고, C에 설정·의존성·생성 및 로딩 명령과 색인 파일 해시를 전달한다. 청크 해시가 바뀌면 다시 색인한다.
3. Linux x86_64·Python 3.12에서 설치, 색인 로딩, 공개·합성 질문 검색을 확인한다. VM 메모리가 약 1GB이므로 시작과 검색 시 최대 메모리·지연을 기록한다. B·C가 요청별 단계 결과 전달 계약을 맞춰 `PipelineResult.retrieval`에 단계를 남기고, API는 최종 단계에서 근거를 구성하게 한다.

**완료 증빙:** 코드 PR, 재현 명령, 청크·색인 SHA-256, 모델과 차원, 모델 필터 테스트, 공개 평가셋 확보 후 Hit@5(분모 포함)와 검색 지연을 남긴다. 색인 파일은 허용된 경로로 C에게 전달한다.

## 4. C · VM 배포와 공식 제출 전 점검

1. Ubuntu에 Python 3.12 가상환경과 필요한 의존성을 준비한다. 검증된 검색기와 API 코드를 `main`에 반영한 뒤 배포 후보 SHA를 고정한다. 수업 정책과 이용 조건이 허용하면 A·B 산출물을 VM으로 옮기고 체크섬을 다시 대조한다. 메모리 측정 이후 스왑 필요 여부를 판단한다.
2. 앱 서비스는 systemd로 실행하고 `127.0.0.1:8001`에 바인딩한다. Caddy가 HTTPS를 받아 앱으로 전달하도록 구성한다. OCI 인바운드와 VM 방화벽에서 HTTPS 및 인증서 발급에 필요한 포트만 열고, SSH는 관리자 접속 범위로 제한한다. OpenAI 키는 서버의 보호된 서비스 환경 파일을 통해 주입한다. Runner의 평가 엔드포인트는 [API 계약](API.md)에 따라 별도 인증 없이 호출 가능해야 한다.
3. VM 내부와 외부망 양쪽에서 `/health`를 확인하고, 공개 DEV 질문으로 `/agent/invoke`의 근거·거부 동작을 검증한다. 공개 DEV 10문항의 60초 제한, `usage`의 공식 모델명과 실측 토큰 합계, 실행 SHA·설정·색인 일치까지 확인한 뒤 Portal Preflight를 실행한다. 재실행 시점과 최종 제출 절차는 [API 계약](API.md)을 따른다.
4. 제출 전에 실패하면 Portal 제출을 보류하고 실패 단계를 C가 기록한다. 이전에 검증한 배포가 있으면 코드 SHA·설정·청크·색인을 같은 조합으로 되돌려 다시 점검한다. 제출한 뒤에는 평가가 끝날 때까지 해당 조합과 엔드포인트를 유지한다.

**공유 범위:** PR에는 명령, 커밋, 해시, 집계, 판정만 기록한다. PDF·청크·색인·키와 비공개 평가 질문·응답은 Git이나 보고서에 넣지 않는다.
