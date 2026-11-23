#!/usr/bin/env bash
# 검증된 청크·색인 조합을 Runner VM 으로 옮긴다 (역할 C). 로컬(Git Bash 등) 저장소 루트에서 실행.
#
#   BRAG_VM_HOST=ubuntu@<VM IP> scripts/sync_vm_data.sh
#   BRAG_VM_HOST·BRAG_VM_KEY(기본 ~/.ssh/brag_oci)는 .env 에 적어 두면 생략할 수 있다 (.env.example).
#
# - 입력: data/processed/chunks.jsonl (A 인수인계 파일), data/index/ (B 색인: index_meta.json + 벡터 파일).
#   configs/base.yaml 의 data.chunks / data.index_dir 와 같은 경로다.
# - VM 의 임시 폴더(data/.incoming)에 먼저 받고, scripts/verify_vm_data.py 로 청크 해시·색인 메타
#   (chunks_sha256, embedding_model)·ChunkStore 로딩을 대조한다. 통과할 때만 서비스 경로와 바꾸고 재시작한다.
#   실패하면 기존 데이터는 그대로 둔다. 재시작 후에는 설정 경로(서비스가 실제로 읽는 파일)를 한 번 더 대조하고
#   서비스 메모리를 출력한다. 먼저 scripts/deploy_vm.sh 로 이 스크립트가 든 커밋을 배포해야 한다.
# - PDF 원본은 옮기지 않는다 (서버는 청크·색인과 커밋된 data/manifest.json 만 읽는다).
# - 실행 전 팀 승인과 운영 자료 이용 규칙 확인이 필요하다 (docs/DEPLOY.md §4-1).
# - 파일은 SSH 로만 옮기고 저장소·로그에 넣지 않는다. 출력은 해시·개수·모델명뿐이다.
set -euo pipefail
# .env 에서 VM 접속 값만 읽는다 (source 하지 않음 → API 키 등 다른 값은 셸에 올리지 않음). 셸 환경 변수가 우선
env_get() { [ -f .env ] && sed -n "s/^$1=//p" .env | tail -1 | tr -d '\r' | sed 's/^"\(.*\)"$/\1/'; return 0; }
HOST="${BRAG_VM_HOST:-$(env_get BRAG_VM_HOST)}"
[ -n "$HOST" ] || { echo "BRAG_VM_HOST=ubuntu@<VM IP> 를 .env 또는 환경 변수로 지정하세요" >&2; exit 2; }
KEY="${BRAG_VM_KEY:-$(env_get BRAG_VM_KEY)}"
KEY="${KEY:-$HOME/.ssh/brag_oci}"
KEY="${KEY/#\~/$HOME}"
SSH=(ssh -i "$KEY" -o BatchMode=yes)
CHUNKS=data/processed/chunks.jsonl
INDEX=data/index

[ -f "$CHUNKS" ] || { echo "청크 파일 없음: $CHUNKS" >&2; exit 2; }
[ -f "$INDEX/index_meta.json" ] || { echo "색인 메타 없음: $INDEX/index_meta.json" >&2; exit 2; }
SHA="$(sha256sum "$CHUNKS" | cut -d' ' -f1)"
echo "로컬 chunks sha256 = $SHA"

"${SSH[@]}" "$HOST" "rm -rf /opt/brag/data/.incoming && mkdir -p /opt/brag/data/.incoming"
tar -C data -cf - processed/chunks.jsonl index | "${SSH[@]}" "$HOST" "tar -C /opt/brag/data/.incoming -xf -"

"${SSH[@]}" "$HOST" "set -e
cd /opt/brag
CONFIG=\$(sed -n 's/^BRAG_CONFIG=//p' /etc/brag/brag.conf | tail -1)
[ -n \"\$CONFIG\" ] || { echo '/etc/brag/brag.conf 에 BRAG_CONFIG 가 없습니다' >&2; exit 2; }
.venv/bin/python scripts/verify_vm_data.py --chunks data/.incoming/processed/chunks.jsonl \
  --index-dir data/.incoming/index --config \"\$CONFIG\" --expect-sha '$SHA' \
  || { echo '반입 대조 실패 — 서비스 데이터는 바꾸지 않음' >&2; exit 1; }
mkdir -p data/processed
rm -rf data/index.prev data/processed/chunks.jsonl.prev
[ -e data/index ] && mv data/index data/index.prev
[ -e data/processed/chunks.jsonl ] && mv data/processed/chunks.jsonl data/processed/chunks.jsonl.prev
mv data/.incoming/index data/index
mv data/.incoming/processed/chunks.jsonl data/processed/chunks.jsonl
rm -rf data/.incoming
sudo systemctl restart brag-agent
ok=
# 검색기(Kiwi·색인) 로딩 뒤에 포트가 열린다. 메모리 압박 시 110초 이상 걸린 적이 있어 최대 약 180초 기다린다 (deploy_vm.sh 와 같음).
n0=\$(systemctl show -p NRestarts --value brag-agent)
for i in \$(seq 1 90); do
  curl -sf -m 5 http://127.0.0.1:8001/health && { ok=1; echo; echo \"health 확인: 재시작 후 약 \$((i * 2))초\"; break; }
  systemctl is-failed -q brag-agent && break
  [ \"\$(systemctl show -p NRestarts --value brag-agent)\" != \"\$n0\" ] && { echo '서비스가 재시작 루프에 빠짐 (NRestarts 증가) — journalctl -u brag-agent 확인. 이전 데이터는 *.prev 에 있음' >&2; exit 1; }
  sleep 2
done
[ -n \"\$ok\" ] || { echo 'health 실패 (최대 약 180초 대기) — journalctl -u brag-agent 확인. 이전 데이터는 *.prev 에 있음' >&2; exit 1; }
echo
echo '--- 서비스 시작 후: 설정 경로(data.chunks / data.index_dir)의 실제 파일 재대조'
.venv/bin/python scripts/verify_vm_data.py --config \"\$CONFIG\" --expect-sha '$SHA' \
  || { echo '서비스가 읽는 파일이 반입본과 다름 — 설정의 data.chunks / data.index_dir 확인' >&2; exit 1; }
systemctl show brag-agent -p MemoryCurrent -p MemoryPeak -p ActiveEnterTimestamp"
echo
echo "데이터 반영 완료 (chunks sha256 $SHA). 이전 데이터는 VM 의 data/index.prev, chunks.jsonl.prev 에 있습니다."
