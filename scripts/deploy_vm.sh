#!/usr/bin/env bash
# main(기본 origin/main)을 Runner VM 에 배포한다 (역할 C). 로컬(Git Bash 등)에서 저장소 루트에서 실행.
#
#   BRAG_VM_HOST=ubuntu@<VM IP> scripts/deploy_vm.sh [ref]
#   BRAG_VM_HOST·BRAG_VM_KEY(기본 ~/.ssh/brag_oci)는 .env 에 적어 두면 생략할 수 있다 (.env.example).
#
# - VM 에 GitHub 인증을 두지 않도록 git bundle 로 커밋을 복사한다. VM 의 /opt/brag 에 .git 이 있어
#   /health 의 git_sha 가 배포 커밋과 같다 → 제출 SHA 와 대조한다 (docs/API.md 고정 버전 배포).
# - 설치 extra 는 VM 의 /etc/brag/brag.conf 의 BRAG_EXTRAS (없으면 api,generate). RAG 전환 시 retrieve 추가.
# - 데이터(청크·색인)는 scripts/sync_vm_data.sh, 비밀 값(OpenAI 키)은 사람이 VM 에서 직접 넣는다 (docs/DEPLOY.md).
set -euo pipefail
REF="${1:-origin/main}"
# .env 에서 VM 접속 값만 읽는다 (source 하지 않음 → API 키 등 다른 값은 셸에 올리지 않음). 셸 환경 변수가 우선
env_get() { [ -f .env ] && sed -n "s/^$1=//p" .env | tail -1 | tr -d '\r' | sed 's/^"\(.*\)"$/\1/'; return 0; }
HOST="${BRAG_VM_HOST:-$(env_get BRAG_VM_HOST)}"
[ -n "$HOST" ] || { echo "BRAG_VM_HOST=ubuntu@<VM IP> 를 .env 또는 환경 변수로 지정하세요" >&2; exit 2; }
KEY="${BRAG_VM_KEY:-$(env_get BRAG_VM_KEY)}"
KEY="${KEY:-$HOME/.ssh/brag_oci}"
KEY="${KEY/#\~/$HOME}"
SSH=(ssh -i "$KEY" -o BatchMode=yes)

git fetch -q origin
FULL_REF="$(git rev-parse --symbolic-full-name "$REF")"
[ -n "$FULL_REF" ] || { echo "브랜치·원격 ref 이름을 주세요 (예: origin/main): $REF" >&2; exit 2; }
SHA="$(git rev-parse "$REF")"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
git bundle create -q "$TMP/brag.bundle" "$FULL_REF"
scp -i "$KEY" -q "$TMP/brag.bundle" "$HOST:/tmp/brag.bundle"

"${SSH[@]}" "$HOST" "set -e
cd /opt/brag
git fetch -q /tmp/brag.bundle '+$FULL_REF:refs/remotes/bundle/deploy'
git checkout -q -B main '$SHA'
EXTRAS=\$(sed -n 's/^BRAG_EXTRAS=//p' /etc/brag/brag.conf | tail -1)
EXTRAS=\${EXTRAS:-api,generate}
case \$EXTRAS in *[!a-z,]*) echo \"BRAG_EXTRAS 형식 오류: \$EXTRAS\" >&2; exit 2 ;; esac
.venv/bin/pip install -q -e \".[\$EXTRAS]\"
sudo systemctl restart brag-agent
# 검색기(Kiwi·색인) 로딩 뒤에 포트가 열린다. 메모리 압박 시 110초 이상 걸린 적이 있어 최대 약 180초 기다린다.
# Restart=always 유닛은 is-failed 가 되지 않을 수 있으므로 NRestarts 증가로 빠른 실패를 잡는다.
n0=\$(systemctl show -p NRestarts --value brag-agent)
for i in \$(seq 1 90); do
  curl -sf -m 5 http://127.0.0.1:8001/health && { echo; echo \"health 확인: 재시작 후 약 \$((i * 2))초\"; exit 0; }
  systemctl is-failed -q brag-agent && break
  [ \"\$(systemctl show -p NRestarts --value brag-agent)\" != \"\$n0\" ] && { echo '서비스가 재시작 루프에 빠짐 (NRestarts 증가) — journalctl -u brag-agent 확인' >&2; exit 1; }
  sleep 2
done
echo 'health 실패 (최대 약 180초 대기) — journalctl -u brag-agent 확인' >&2; exit 1"
echo
echo "배포 완료: $SHA ($REF). 제출 SHA 와 /health 의 git_sha 를 대조하세요."
