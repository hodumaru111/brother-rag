#!/usr/bin/env bash
# 팀원 SSH 공개키를 Runner VM 에 등록·삭제·조회한다 (역할 C 가 로컬 저장소 루트에서 실행).
#
#   scripts/add_vm_key.sh <팀원 공개키.pub> <이름>     # 등록 (이름: 영문 소문자·숫자·-, 예: yejin)
#   scripts/add_vm_key.sh --remove <이름>              # 삭제 (평가 종료 후 등 접근 회수)
#   scripts/add_vm_key.sh --list                       # 등록된 키 목록 (종류·이름만)
#
# - 공개키(.pub) 한 줄만 받는다. 개인키는 받지도 보내지도 않는다 (개인키 형식이면 거부).
# - 팀원 키는 주석을 brag-team-<이름> 으로 바꿔 등록하므로 C 의 키(다른 주석)는 --remove 로 지워지지 않는다.
# - VM 접속 값은 .env 의 BRAG_VM_HOST·BRAG_VM_KEY (셸 환경 변수가 우선). 절차는 docs/DEPLOY.md §4-2.
set -euo pipefail
env_get() { [ -f .env ] && sed -n "s/^$1=//p" .env | tail -1 | tr -d '\r' | sed 's/^"\(.*\)"$/\1/'; return 0; }
HOST="${BRAG_VM_HOST:-$(env_get BRAG_VM_HOST)}"
[ -n "$HOST" ] || { echo "BRAG_VM_HOST=ubuntu@<VM IP> 를 .env 또는 환경 변수로 지정하세요" >&2; exit 2; }
KEY="${BRAG_VM_KEY:-$(env_get BRAG_VM_KEY)}"
KEY="${KEY:-$HOME/.ssh/brag_oci}"
KEY="${KEY/#\~/$HOME}"
SSH=(ssh -i "$KEY" -o BatchMode=yes "$HOST")
AUTH='~/.ssh/authorized_keys'

usage() { sed -n '4,6p' "$0" | sed 's/^# *//' >&2; exit 2; }
check_name() { [[ "$1" =~ ^[a-z0-9-]{1,32}$ ]] || { echo "이름은 영문 소문자·숫자·- 만: $1" >&2; exit 2; }; }

case "${1:-}" in
  --list)
    "${SSH[@]}" "awk '{print \$1, \$NF}' $AUTH"
    ;;
  --remove)
    NAME="${2:-}"; [ -n "$NAME" ] || usage; check_name "$NAME"
    "${SSH[@]}" "set -e; before=\$(wc -l < $AUTH); sed -i '/ brag-team-$NAME\$/d' $AUTH; after=\$(wc -l < $AUTH)
echo \"brag-team-$NAME 삭제: \$((before - after))개\""
    ;;
  ""|-*)
    usage
    ;;
  *)
    PUB="$1"; NAME="${2:-}"; [ -n "$NAME" ] || usage; check_name "$NAME"
    [ -f "$PUB" ] || { echo "공개키 파일 없음: $PUB" >&2; exit 2; }
    if grep -q "PRIVATE KEY" "$PUB"; then
      echo "개인키입니다. .pub 공개키 파일만 받으세요 (개인키는 팀원이 다시 만들어야 안전합니다)." >&2; exit 2
    fi
    LINES="$(grep -cv '^[[:space:]]*$' "$PUB" || true)"
    [ "$LINES" = 1 ] || { echo "공개키는 한 줄이어야 합니다 ($LINES줄)" >&2; exit 2; }
    read -r TYPE BODY _ < <(tr -d '\r' < "$PUB" | grep -v '^[[:space:]]*$')
    [[ "$TYPE" =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521))$ ]] || { echo "지원하지 않는 키 종류: $TYPE" >&2; exit 2; }
    [[ "$BODY" =~ ^[A-Za-z0-9+/]+=*$ ]] || { echo "공개키 본문 형식 오류" >&2; exit 2; }
    "${SSH[@]}" "set -e; umask 077; mkdir -p ~/.ssh; touch $AUTH
if grep -qF '$BODY' $AUTH; then echo '이미 등록된 키입니다'; exit 0; fi
sed -i '/ brag-team-$NAME\$/d' $AUTH
if [ -n \"\$(tail -c 1 $AUTH)\" ]; then printf '\\n' >> $AUTH; fi
echo '$TYPE $BODY brag-team-$NAME' >> $AUTH
echo 'brag-team-$NAME 등록 완료'"
    ;;
esac
