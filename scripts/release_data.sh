#!/usr/bin/env bash
# 새 문서(make add-doc) 머지 후 Runner VM 반영을 정해진 순서로 한다 (역할 C). 저장소 루트에서 실행.
#
#   scripts/release_data.sh [ref]          # 기본 origin/main  (make release-data)
#
# 순서가 중요하다 (Day-2 QSG 반영 때 정한 절차):
#   1. scripts/deploy_vm.sh <ref>   : 코드·manifest·설정을 먼저 배포한다. 새 manifest 는 옛 청크의 상위집합이라 그대로 기동된다
#   2. scripts/sync_vm_data.sh      : 그다음 청크·색인을 옮긴다. 반대로 하면 서버가 새 청크를 등록되지 않은 문서로 보고 시작을 거부한다
#   3. VM 의 /health 로 git_sha 가 <ref> 와 같은지, 청크 해시가 로컬과 같은지 확인한다
#
# - 공식 채점이 진행 중일 수 있으면 실행하지 않는다 (Runner 가 VM 을 실시간 호출한다).
# - 로컬 data/processed/chunks.jsonl·data/index 는 <ref> 의 manifest 로 만든 것이어야 한다 (make add-doc 결과).
# - 실행 설정(BRAG_CONFIG)은 바꾸지 않는다. 설정 전환은 따로 한다 (docs/DEPLOY.md).
set -euo pipefail
REF="${1:-origin/main}"
env_get() { [ -f .env ] && sed -n "s/^$1=//p" .env | tail -1 | tr -d '\r' | sed 's/^"\(.*\)"$/\1/'; return 0; }
HOST="${BRAG_VM_HOST:-$(env_get BRAG_VM_HOST)}"
[ -n "$HOST" ] || { echo "BRAG_VM_HOST=ubuntu@<VM IP> 를 .env 또는 환경 변수로 지정하세요" >&2; exit 2; }
KEY="${BRAG_VM_KEY:-$(env_get BRAG_VM_KEY)}"
KEY="${KEY:-$HOME/.ssh/brag_oci}"
KEY="${KEY/#\~/$HOME}"
SSH=(ssh -i "$KEY" -o BatchMode=yes)

git fetch -q origin
SHA_FULL="$(git rev-parse "$REF")"
SHA7="${SHA_FULL:0:7}"

# 로컬 데이터가 <ref> 의 manifest 와 맞는지 먼저 본다 (맞지 않으면 VM 을 건드리지 않는다)
if ! git diff --quiet "$REF" -- data/manifest.json configs/base.yaml; then
  echo "로컬 data/manifest.json 또는 configs/base.yaml 이 $REF 와 다릅니다. 머지된 커밋으로 맞춘 뒤 실행하세요" >&2
  exit 2
fi
"${PYTHON:-python}" scripts/verify_handoff.py --skip-pdf >/dev/null || { echo "로컬 청크가 manifest 와 맞지 않습니다 (verify_handoff)" >&2; exit 2; }
LOCAL_SHA="$(sha256sum data/processed/chunks.jsonl | cut -d' ' -f1)"
# 오래된 색인(청크와 다른 해시)이면 VM 을 재시작하기 전에 멈춘다 (Codex 리뷰)
"${PYTHON:-python}" scripts/verify_vm_data.py --config configs/base.yaml --expect-sha "$LOCAL_SHA" >/dev/null \n  || { echo "로컬 청크·색인 검증 실패 (verify_vm_data). VM 은 건드리지 않았습니다" >&2; exit 2; }

echo "== 1/3 코드·manifest 배포 ($REF = $SHA7)"
bash scripts/deploy_vm.sh "$REF"

echo "== 2/3 청크·색인 동기화 (로컬 chunks $LOCAL_SHA)"
bash scripts/sync_vm_data.sh

echo "== 3/3 확인"
HEALTH="$("${SSH[@]}" "$HOST" 'curl -sf -m 10 http://127.0.0.1:8001/health')"
echo "$HEALTH"
case "$HEALTH" in
  *"\"git_sha\":\"$SHA7"*) ;;
  *) echo "VM git_sha 가 $SHA7 이 아닙니다" >&2; exit 1 ;;
esac
VM_SHA="$("${SSH[@]}" "$HOST" 'sha256sum /opt/brag/data/processed/chunks.jsonl' | cut -d' ' -f1)"
[ "$VM_SHA" = "$LOCAL_SHA" ] || { echo "VM 청크 해시가 로컬과 다릅니다: $VM_SHA" >&2; exit 1; }
echo
echo "반영 완료: $SHA7, chunks $LOCAL_SHA"
echo "다음: 새 문서 관련 질문 몇 개를 공개 주소로 확인하고, Portal Preflight 에서 SHA 를 대조한다."
echo "롤백: VM 의 data/index.prev·chunks.jsonl.prev 로 되돌리거나 이전 SHA 로 scripts/deploy_vm.sh 재실행"
