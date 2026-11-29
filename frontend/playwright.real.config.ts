import { mkdtempSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";

import { defineConfig, devices } from "@playwright/test";

// 실제 백엔드 E2E 설정(스펙 3.11 5). MSW 없이 프록시 모드 Vite(`VITE_API_TARGET`)와 실제 FastAPI를 띄운다.
// 앱 클라이언트는 `location.origin`을 기준 URL로 쓰므로 브라우저는 Vite에만 붙고 `/api`는 프록시로 넘어간다.
// 기존 `pnpm e2e`(playwright.config.ts, testDir `tests/e2e`)는 `tests/e2e-real`을 수집하지 않는다.
const BACKEND_PORT = 8791;
const VITE_PORT = 5181;
const BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`;
const BASE_URL = `http://localhost:${VITE_PORT}`;
const DEMO_DATE = "2026-11-27";

// 백엔드 VAR_DIR은 OS 임시 디렉토리 아래 새로 만든다(저장소 `var/`를 건드리지 않는다). 앱이 시작할 때 시드를 넣는다.
// 설정 파일은 워커 프로세스에서도 다시 읽히므로 환경 변수로 경로를 물려주고, 만든 메인 프로세스만 끝날 때 지운다.
const VAR_DIR_ENV = "E2E_REAL_VAR_DIR";
const inheritedVarDir = process.env[VAR_DIR_ENV];
const varDir = inheritedVarDir ?? mkdtempSync(path.join(os.tmpdir(), "nutrisight-e2e-real-"));
if (inheritedVarDir === undefined) {
  process.env[VAR_DIR_ENV] = varDir;
  process.env.E2E_REAL_DEMO_DATE = DEMO_DATE;
  // 웹 서버 종료 뒤(프로세스 종료 시점)에 지운다
  process.on("exit", () => rmSync(varDir, { recursive: true, force: true }));
}

export default defineConfig({
  testDir: "tests/e2e-real",
  outputDir: "test-results/e2e-real",
  fullyParallel: false,
  // 한 백엔드·한 DB를 공유하므로 직렬로 돈다
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  reporter: "list",
  use: {
    baseURL: BASE_URL,
    viewport: { width: 390, height: 844 },
    trace: "retain-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"], viewport: { width: 390, height: 844 } },
    },
  ],
  webServer: [
    {
      command: `uv run --frozen --directory ../backend uvicorn app.main:app --host 127.0.0.1 --port ${BACKEND_PORT}`,
      url: `${BACKEND_URL}/api/health`,
      env: {
        VAR_DIR: varDir,
        DEMO_DATE,
        FAKE_INTAKE_DELAY_S: "0.5",
        // 셸 환경 변수나 `backend/.env`가 있어도 Fake 구현(실패 시나리오 없음)과 SQLite 환자 데이터로 고정한다
        FAKE_INTAKE_SCENARIOS: "{}",
        INTAKE_ADAPTER: "fake",
        NUTRITION_ENGINE: "fake",
        GUIDELINE_SEARCH: "fake",
        PATIENT_DATA: "sqlite",
        RECOMMENDER: "fake",
        // 대화 에이전트도 가짜 채팅 모델로 고정해 API 키 없이 실제 백엔드를 띄운다
        AGENT: "fake",
      },
      // 저장소 `var/`를 쓰는 개발 서버를 재사용하지 않는다. 포트가 이미 쓰이면 실행이 바로 실패한다
      reuseExistingServer: false,
      timeout: 120_000,
      gracefulShutdown: { signal: "SIGTERM", timeout: 5_000 },
    },
    {
      command: `pnpm dev --port ${VITE_PORT} --strictPort`,
      url: BASE_URL,
      // 셸에 `VITE_API_MOCK`이 남아 있어도 MSW를 끄고 프록시 모드로 띄운다
      env: { VITE_API_TARGET: BACKEND_URL, VITE_API_MOCK: "" },
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
});
