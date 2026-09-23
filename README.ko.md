# PDF 프리젠터

[English README](README.md)

PDF 슬라이드를 PowerPoint 발표자 도구처럼 멀티 디스플레이로 발표하는 앱입니다 (LaTeX Beamer, PowerPoint/Keynote 내보내기 등 모든 PDF).

- **발표자 화면**: 현재 슬라이드(주석 가능) + 다음 슬라이드 미리보기 + 경과 타이머 + 현재 시각
- **청중 화면**: 현재 슬라이드 전체화면 (레이저·펜·형광펜 실시간 미러링)

![발표자 화면](docs/presenter-view.png)

## 실행

**Windows (포터블)**: [Releases](../../releases)에서 `PDF-Presenter.exe`를 내려받아 더블클릭 — 설치·Python 불필요, USB나 다른 PC로 복사해도 그대로 실행됩니다. `Ctrl+O`로 PDF를 열거나, PDF 파일을 창·exe 위로 끌어다 놓으세요.

**소스로 실행:**

```
pip install -r requirements.txt
python pdf_presenter.py [slides.pdf]
```

디스플레이가 2개 이상이면 PDF를 여는 순간 청중 화면이 보조 디스플레이에 자동으로 전체화면 표시됩니다.

## 단축키

| 키 | 기능 |
|---|---|
| `→` `↓` `Space` `PgDn` | 다음 슬라이드 (리모컨 지원) |
| `←` `↑` `Backspace` `PgUp` | 이전 슬라이드 |
| `Home` / `End` | 첫 / 마지막 슬라이드 |
| `L` / `P` / `H` / `E` | 레이저 / 펜 / 형광펜 / 지우개 |
| `1` `2` `3` `4` | 색 선택: 빨강 / 파랑 / 오렌지 / 초록 |
| `B` | 검은 화면 토글 |
| `F5` | 청중 화면 표시/숨김 (청중 화면에서 `Esc` = 숨김) |
| `F6` | 발표자↔청중 디스플레이 교체 |
| `Ctrl+=` / `Ctrl+-` | 스크립트 글자 크게 / 작게 |
| `Shift+↓` / `Shift+↑` | 스크립트 스크롤 |
| `Ctrl+Z` | 마지막 획 취소 |
| `Ctrl+Delete` | 현재 페이지 주석 전체 삭제 |
| `Ctrl+O` | PDF 열기 |

단축키는 어느 창에 포커스가 있어도 동작합니다.

## 마우스·터치 입력 (발표자 화면과 청중 화면 모두 동일)

- **레이저 모드**: 마우스를 올리면 빨간 점이 두 화면에 표시. 클릭 = 다음, 오른쪽 클릭 = 이전, 휠 = 페이지 이동
- **펜 / 형광펜**: 드래그로 그리기 (두 화면에 실시간 미러링, 페이지별로 저장)
  - 스타일러스(Windows Ink)로 그리면 **필압에 따라 두께가 변합니다**. 스타일러스를 뒤집으면 지우개.
  - 터치스크린 전자교탁이면 청중 화면(전체화면)에 직접 쓸 수 있습니다.
- **지우개**: 획을 클릭하면 그 획 삭제
- 주석은 발표 중에만 유지되며 PDF 파일은 수정하지 않습니다.

## 발표 스크립트 (발표자 노트)

PDF 각 페이지의 **텍스트 주석(스티키 노트)** 내용을 그 페이지의 스크립트로 읽어, 발표자 화면의 다음 슬라이드 아래에 표시합니다. 별도 설정은 필요 없습니다 — 주석이 있는 PDF를 열면 스크립트 패널이 나타나고, 없으면 숨겨집니다. 청중 화면에는 절대 표시되지 않으며, 노트 아이콘도 슬라이드에서 숨겨집니다.

- 빈 줄로 문단을 구분하고, 문단 첫머리의 `[머리표]`는 강조 표시됩니다.
- `Ctrl+=` / `Ctrl+-`로 글자 크기 조절(기억됨), `Shift+↓` / `Shift+↑`로 스크롤.
- LaTeX/Beamer에서는 `pdfcomment` 패키지(`\pdfcomment{...}`)나 pdfpc 방식 노트(`\pdfpcnote{...}`) 등으로 만들 수 있고, PDF 편집기의 "메모 추가" 기능으로 넣어도 됩니다.

## 포터블 exe 빌드

```
pip install pyinstaller
python -m PyInstaller --onefile --windowed --clean --name PDF-Presenter --icon pdf_presenter.ico pdf_presenter.py
```

## 라이선스

[AGPL-3.0](LICENSE). PyQt6(GPL v3)와 PyMuPDF(AGPL v3)를 사용하므로 결합 저작물은 AGPL-3.0으로 배포됩니다.
