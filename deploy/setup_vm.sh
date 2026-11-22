#!/usr/bin/env bash
# VM 최초 설정 (Ubuntu 24.04, 역할 C). VM 안에서 저장소 루트(/opt/brag)에서 한 번 실행한다. 여러 번 실행해도 안전하다.
#
#   BRAG_DOMAIN=<공인IP를-로바꾼>.sslip.io bash deploy/setup_vm.sh
#
# 하는 일: 스왑 2GB · 패키지(python3-venv, git, caddy) · 설정 파일 · venv 설치 · systemd 서비스 · VM 방화벽 80/443 · Caddy https
# 하지 않는 일(사람이 직접):
#   - 클라우드 보안 목록(OCI Security List) 인바운드 TCP 80, 443 허용
#   - OpenAI 키: sudo nano /etc/brag/env  →  OPENAI_API_KEY=...  (권한 600, 저장소·로그에 넣지 않음)
#   - 코드 배포는 로컬에서 scripts/deploy_vm.sh
set -euo pipefail
: "${BRAG_DOMAIN:?BRAG_DOMAIN 이 필요합니다 (예: 1-2-3-4.sslip.io)}"
REPO=/opt/brag
cd "$REPO"

# 1. 스왑 (메모리 1GB VM 보완)
if ! swapon --show | grep -q /swapfile; then
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap -q /swapfile && sudo swapon /swapfile
  grep -q "^/swapfile " /etc/fstab || echo "/swapfile none swap sw 0 0" | sudo tee -a /etc/fstab >/dev/null
fi

# 2. 패키지
sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv python3-pip git caddy >/dev/null

# 3. 설정·비밀 파일 (비밀 값은 비워 둔다)
#    BRAG_EXTRAS: 설치할 pyproject extra. 실제 RAG 전환 시 api,generate,retrieve 로 바꾼다 (B 검색기 PR 이후)
sudo mkdir -p /etc/brag
[ -f /etc/brag/brag.conf ] || printf 'BRAG_CONFIG=configs/experiments/smoke.yaml
BRAG_EXTRAS=api,generate
' | sudo tee /etc/brag/brag.conf >/dev/null
[ -f /etc/brag/env ] || echo "# OPENAI_API_KEY=... (사람이 직접 입력)" | sudo tee /etc/brag/env >/dev/null
sudo chown root:root /etc/brag/env && sudo chmod 600 /etc/brag/env

# 4. Python 환경 (extra 는 brag.conf 의 BRAG_EXTRAS, 없으면 api,generate)
EXTRAS="$(sed -n 's/^BRAG_EXTRAS=//p' /etc/brag/brag.conf | tail -1)"
EXTRAS="${EXTRAS:-api,generate}"
case "$EXTRAS" in *[!a-z,]*) echo "BRAG_EXTRAS 형식 오류: $EXTRAS" >&2; exit 2 ;; esac
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -e ".[$EXTRAS]"

# 5. systemd 서비스
sudo cp deploy/brag-agent.service /etc/systemd/system/brag-agent.service
sudo systemctl daemon-reload
sudo systemctl enable -q --now brag-agent

# 6. VM 방화벽: Oracle Ubuntu 이미지는 22 외 인바운드를 REJECT 하므로, REJECT 줄 위에 80·443 허용을 넣는다
for p in 443 80; do
  if ! sudo iptables -C INPUT -p tcp -m state --state NEW --dport "$p" -j ACCEPT 2>/dev/null; then
    r=$(sudo iptables -L INPUT -n --line-numbers | awk '$2=="REJECT"{print $1; exit}')
    if [ -n "$r" ]; then
      sudo iptables -I INPUT "$r" -p tcp -m state --state NEW --dport "$p" -j ACCEPT
    else
      sudo iptables -A INPUT -p tcp -m state --state NEW --dport "$p" -j ACCEPT
    fi
  fi
done
sudo netfilter-persistent save >/dev/null 2>&1 || sudo sh -c "iptables-save > /etc/iptables/rules.v4"

# 7. Caddy (https 자동 인증서)
sed "s/__BRAG_DOMAIN__/${BRAG_DOMAIN}/" deploy/Caddyfile | sudo tee /etc/caddy/Caddyfile >/dev/null
sudo systemctl reload caddy || sudo systemctl restart caddy

sleep 3
systemctl is-active brag-agent caddy
curl -sf -m 10 http://127.0.0.1:8001/health && echo
echo "완료. 보안 목록 80/443 을 연 뒤 외부에서 https://${BRAG_DOMAIN}/health 를 확인하세요."
