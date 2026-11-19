#!/usr/bin/env bash
# GitHub 저장소 만들기 + 하네스 첫 커밋 + 팀 규칙 적용 (PM 1회 실행)
#
#   bash scripts/bootstrap_repo.sh <owner>/<repo> [A아이디 B아이디 C아이디]
#   예) bash scripts/bootstrap_repo.sh myname/brother-rag alice bob carol
#   공개 저장소로 만들려면: VISIBILITY=public bash scripts/bootstrap_repo.sh ...
#
# GitHub CLI(gh)가 있고 로그인돼 있으면 원격 설정까지 자동, 없으면 로컬 커밋까지 하고 남은 단계를 안내한다.
set -euo pipefail
cd "$(dirname "$0")/.."

REPO="${1:?사용법: bash scripts/bootstrap_repo.sh <owner>/<repo> [A B C]}"
A="${2:-}"; B="${3:-}"; C="${4:-}"
VISIBILITY="${VISIBILITY:-private}"

step() { echo; echo "▶ $*"; }

# 1) CODEOWNERS 에 실제 아이디 채우기
if [ -n "$A" ] && [ -n "$B" ] && [ -n "$C" ]; then
  step "CODEOWNERS: A=@$A B=@$B C=@$C"
  sed -i.bak -e "s/@member-a/@$A/g" -e "s/@member-b/@$B/g" -e "s/@member-c/@$C/g" .github/CODEOWNERS
  rm -f .github/CODEOWNERS.bak
fi

# 2) 로컬 저장소 + 첫 커밋
if [ ! -d .git ]; then
  step "git init (main)"
  git init -q -b main
fi
git config user.name >/dev/null || { echo "❌ git config --global user.name \"이름\" 먼저 설정"; exit 1; }
git config user.email >/dev/null || { echo "❌ git config --global user.email \"메일\" 먼저 설정"; exit 1; }
git add -A
step "커밋 금지 파일 검사"
python scripts/check_forbidden_files.py $(git diff --cached --name-only)
if ! git rev-parse HEAD >/dev/null 2>&1; then
  git commit -q -m "chore(harness): 팀 하네스 초기 구성"
  echo "  첫 커밋 완료: $(git log --oneline -1)"
fi

# 3) gh 없으면 수동 안내
if ! command -v gh >/dev/null 2>&1 || ! gh auth status >/dev/null 2>&1; then
  cat <<MSG

⚠ GitHub CLI(gh)가 없거나 로그인되지 않아 원격 설정은 직접 해야 합니다.
  (gh 설치: https://cli.github.com → gh auth login 후 이 스크립트를 다시 실행해도 됩니다)

  1. github.com/new 에서 '$REPO' 를 README 없이 빈 저장소로 생성 ($VISIBILITY)
  2. git remote add origin https://github.com/$REPO.git
  3. git push -u origin main
  4. 나머지(팀원 초대·보호 규칙·라벨)는 docs/SETUP_GITHUB.md 3~8단계
MSG
  exit 0
fi

# 4) 원격 저장소 생성 + push
if ! git remote get-url origin >/dev/null 2>&1; then
  step "GitHub 저장소 생성: $REPO ($VISIBILITY)"
  gh repo create "$REPO" "--$VISIBILITY" --source . --remote origin --push
else
  git push -u origin main
fi

# 5) 머지 방식: squash 만, 머지 후 브랜치 자동 삭제
step "머지 설정"
gh repo edit "$REPO" --enable-squash-merge --enable-merge-commit=false \
  --enable-rebase-merge=false --delete-branch-on-merge >/dev/null && echo "  squash merge 전용 + 브랜치 자동 삭제"

# 6) 라벨
step "라벨"
while IFS='|' read -r name color desc; do
  gh label create "$name" --repo "$REPO" --color "$color" --description "$desc" --force >/dev/null
  echo "  $name"
done <<'LABELS'
role:A-data|1f77b4|데이터·평가
role:B-retrieval|ff7f0e|검색·최적화
role:C-gen-ops|2ca02c|생성·운영
type:task|cfd3d7|작업
type:exp|9467bd|실험
type:bug|d62728|실패 사례·버그
schema-change|b60205|데이터 계약 변경 - 3명 승인 필요
blocked|000000|막힘
LABELS

# 7) 팀원 초대 (본인 제외)
ME="$(gh api user -q .login)"
for u in "$A" "$B" "$C"; do
  if [ -n "$u" ] && [ "$u" != "$ME" ]; then
    gh api -X PUT "repos/$REPO/collaborators/$u" -f permission=push >/dev/null \
      && echo "  초대: @$u" || echo "  ⚠ @$u 초대 실패 (아이디 확인)"
  fi
done

# 8) main 보호 규칙 (PR 필수·승인 1·CI 통과·force push 금지)
step "main 보호 규칙"
if gh api -X POST "repos/$REPO/rulesets" --input - >/dev/null 2>/tmp/ruleset_err <<'JSON'
{
  "name": "protect-main",
  "target": "branch",
  "enforcement": "active",
  "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
  "rules": [
    {"type": "deletion"},
    {"type": "non_fast_forward"},
    {"type": "required_linear_history"},
    {"type": "pull_request", "parameters": {
      "required_approving_review_count": 1,
      "dismiss_stale_reviews_on_push": true,
      "require_code_owner_review": false,
      "require_last_push_approval": false,
      "required_review_thread_resolution": false}},
    {"type": "required_status_checks", "parameters": {
      "strict_required_status_checks_policy": false,
      "required_status_checks": [{"context": "check"}]}}
  ]
}
JSON
then
  echo "  ✅ 적용됨"
else
  echo "  ⚠ 적용 실패: $(head -c 200 /tmp/ruleset_err)"
  echo "    비공개 저장소 + 무료 계정이면 보호 규칙이 막혀 있을 수 있습니다."
  echo "    → GitHub Pro(학생은 GitHub Education) 확인, 또는 VISIBILITY=public 으로 재생성, 또는 규칙을 약속으로 운영"
fi

echo
echo "✅ 완료: https://github.com/$REPO"
echo "   팀원: 초대 수락 → git clone → bash scripts/setup_env.sh"
