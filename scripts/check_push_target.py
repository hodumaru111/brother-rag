"""main 브랜치로의 직접 push 차단 (pre-commit의 pre-push 단계).

무료 개인 계정의 비공개 저장소는 GitHub 브랜치 보호를 쓸 수 없어서,
"main은 PR로만 머지" 규칙을 로컬 훅으로 지킨다. main 변경은 GitHub에서 PR을 머지해서만 한다.
pre-commit이 넘겨 주는 PRE_COMMIT_REMOTE_BRANCH(예: refs/heads/main)를 검사한다.
"""

from __future__ import annotations

import os
import sys

PROTECTED = {"refs/heads/main"}


def main() -> int:
    target = os.environ.get("PRE_COMMIT_REMOTE_BRANCH", "")
    if target in PROTECTED:
        print(
            f"✗ {target} 로 직접 push 할 수 없습니다. 작업 브랜치를 push 한 뒤 PR로 머지하세요.\n"
            "  예) git switch -c feat/<역할>-<요약> && git push -u origin HEAD"
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
