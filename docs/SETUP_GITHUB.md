# 저장소 개설 가이드 (PM 1회)

## A. 자동 (권장, 약 5분)
사전 준비: Git, Python 3.12 (3.14도 가능), [GitHub CLI](https://cli.github.com) 설치 후 `gh auth login`

```bash
unzip brother-rag-harness.zip && cd brother-rag
git config --global user.name "이름"          # 처음이면
git config --global user.email "GitHub 메일"
bash scripts/bootstrap_repo.sh <내아이디>/brother-rag <A아이디> <B아이디> <C아이디>
```
이 한 줄이 하는 일:
1. `.github/CODEOWNERS`에 실제 아이디 채우기 (A·B·C 역할은 docs/ROLES.md)
2. `git init` → 금지 파일 검사 → 첫 커밋
3. GitHub 저장소 생성(기본 비공개, 공개는 `VISIBILITY=public`) + push
4. squash merge 전용, 머지 후 브랜치 자동 삭제
5. 라벨 8개 생성
6. 팀원 초대 (Write 권한)
7. main 보호 규칙: PR 필수 · 승인 1 · CI(`check`) 통과 · force push·삭제 금지

그다음 본인도 환경을 만든다: `bash scripts/setup_env.sh`

⚠ **비공개 저장소의 보호 규칙**은 무료 개인 계정에서 막혀 있을 수 있다. 스크립트가 실패를 알려 주면
GitHub Education(학생 Pro) 적용 여부를 확인하거나, 공개 저장소로 만들거나(원문·청크·색인은 어차피 커밋 금지),
규칙을 약속으로 운영한다. CI와 pre-commit은 어느 경우든 동작한다.

**이 팀의 선택: 규칙으로 운영.** 보완 장치는 다음과 같다.
- 로컬 훅: `pre-commit install` 이 pre-commit·pre-push 훅을 함께 설치한다. main 직접 커밋(`no-commit-to-branch`)과 main 직접 push(`no-push-to-main`)를 막는다. `make doctor` 가 두 훅 설치 여부를 확인한다.
- CI 감지: main에 push된 커밋이 PR 머지로 들어오지 않았으면 `main-via-pr` 잡이 실패한다. 실패하면 그 커밋을 되돌리는 PR을 연다.
- 한계: 훅은 `--no-verify` 로 우회할 수 있고 CI는 사후 감지만 한다. GitHub 웹 화면에서 main 파일을 직접 편집하지 않는다.

## B. 수동 (gh 없이)
1. github.com/new → 이름 입력, **README·.gitignore 추가하지 않음** → 생성
2. 압축 푼 폴더에서:
   ```bash
   bash scripts/bootstrap_repo.sh <내아이디>/brother-rag <A> <B> <C>   # gh 없으면 로컬 커밋까지만 하고 멈춤
   git remote add origin https://github.com/<내아이디>/brother-rag.git
   git push -u origin main
   ```
3. Settings → Collaborators → 팀원 2명 초대 (Write)
4. Settings → General → Pull Requests: **Allow squash merging만** 체크, **Automatically delete head branches** 체크
5. Settings → Rules → Rulesets → New branch ruleset, 대상 Default branch
   - Restrict deletions, Block force pushes, Require linear history
   - Require a pull request before merging — approvals 1, Dismiss stale approvals
   - Require status checks to pass — `check` (첫 CI 실행 후 목록에 나타남)
6. Issues → Labels: `role:A-data` `role:B-retrieval` `role:C-gen-ops` `type:task` `type:exp` `type:bug` `schema-change` `blocked`

## C. 프로젝트 보드 (공통)
Projects → New project → Board. 열: `Backlog` / `Today` / `In Progress` / `Review` / `Done`.
시작할 때 docs/ROLES.md 작업 순서를 이슈로 쪼개 Backlog에 넣는다.

## D. 팀원 첫 실행 (각자)
```bash
git clone https://github.com/<owner>/brother-rag.git && cd brother-rag
bash scripts/setup_env.sh          # Windows PowerShell: scripts\setup_env.ps1
# 공식 PDF 두 개를 data/raw/ 에 복사 (팀 공유 드라이브)
python scripts/doctor.py --fix-names
```
❌ 없이 끝난 doctor 화면을 팀 채널에 올린다 → 첫 번째 재현 증빙.
