# DaveBlogHelper

사진 + 짧은 메모를 입력하면 **Dave 스타일 네이버 블로그 글**을 자동 생성하는 로컬 도구.

맛집 / 여행 / 제품 리뷰에 특화.

## 상태

**동작.** FastAPI 웹앱으로 사진+메모 → Dave 스타일 초안(본문 + 제목 6 + 해시태그 20 + 총평 10)
생성까지 end-to-end 구현됨. 생성 백엔드는 Claude 구독(`claude -p` 헤드리스).

- 설계 문서: [docs/DESIGN.md](docs/DESIGN.md)
- Dave 스타일 사양: [docs/dave-style.md](docs/dave-style.md)

## 실행

```bash
bash scripts/run.sh          # http://localhost:8000 (폰: 같은 WiFi LAN IP, 스크립트가 출력)
```

전제: `pip install -r requirements.txt` + `claude` CLI 설치·로그인(Claude Pro/Max 구독).
모델은 기본값 사용, 바꾸려면 `.env` 의 `DAVE_MODEL=sonnet|opus`.

**워크플로:** 브라우저 폼에서 ① 카테고리(맛집/여행/제품) ② 막 쓴 메모 ③ 사진 N장 업로드
→ 결과 화면에서 본문/제목/해시태그/총평을 복사 → 네이버 에디터에 붙여넣고 `[PHOTO:N]` 자리에
해당 번호 사진을 끌어다 놓는다. 결과는 `output/{날짜}_{장소}.md` 로도 저장됨.

> 톤 모사는 `references/{카테고리}/` 의 최신 3편을 매 호출에 동봉해서 한다.
> 카테고리별 reference 가 많을수록 문체가 더 정확해진다 (현재 맛집 4편 / 여행·제품 0편).

## 핵심 아이디어

- 입력: 사진 N장 + 짧은 메모 + 카테고리(맛집/여행/제품)
- 출력: 네이버 에디터에 그대로 붙여넣을 수 있는 본문 + 제목 후보 6개 + 해시태그 20개 + 한 줄 총평 후보 10개
- 차별점:
  1. Vision으로 사진의 구체 디테일을 AI가 직접 추출
  2. 사용자 본인 과거 글 3편을 매 호출에 동봉 → 톤 모사 강화
  3. 한 화면 입력 → 한 화면 결과 (풀패키지)

## 발행 방식

수동 복붙. 결과 본문에 `[PHOTO:N]` 마커가 들어있고, 사용자는 네이버 에디터에서 그 자리에 해당 번호 사진을 끌어다 놓는다.

## Reference 수집

이미 발행된 Dave 블로그 글을 톤 모사용 reference로 가져오는 스크립트:

```bash
pip install -r requirements.txt

python scripts/ingest_naver.py \
    https://blog.naver.com/idave0609/<logNo> \
    --category 맛집 --slug <장소-slug> \
    --place "<상호명>" --location "<지역>" \
    --date YYYY-MM-DD \
    --keywords "키워드1, 키워드2, ..."
```

→ `references/{category}/{slug}.md` 자동 생성.

방법론 상세: [docs/DESIGN.md §6.3](docs/DESIGN.md)
