# Nourish

Source of [Nourish](https://autonomous-money-making-system.pages.dev), a Hugo site about healthy recipes, home cooking and practical nutrition.

- `site/`: the Hugo site and its articles
- `scripts/`: writes articles and recipe Shorts, adds research references and photos
- `.github/workflows/`: daily article, daily Short, and site deploy

The e-books, checkout code, music and photo library are not in this repository. Workflows fetch them with a read-only key while they run.

Credentials are GitHub Actions secrets. Workflows run only on a schedule, on pushes by the owner, or by hand; none runs on pull requests.

Content and images: all rights reserved, except third-party photos, which keep the licence shown in their credit.
