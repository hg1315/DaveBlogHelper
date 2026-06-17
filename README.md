# DaveBlogHelper

사진 + 짧은 메모를 입력하면 **Dave 스타일 네이버 블로그 글**을 자동 생성하는 로컬 도구.

맛집 / 여행 / 제품 리뷰에 특화.

## 상태

설계 단계. 아직 구현 코드 없음.

- 설계 문서: [docs/DESIGN.md](docs/DESIGN.md)
- Dave 스타일 사양: [docs/dave-style.md](docs/dave-style.md)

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
