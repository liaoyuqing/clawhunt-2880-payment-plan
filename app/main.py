"""FastAPI 应用装配。"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.crm_payment_plans import router
from app.services.payment_plan.errors import PaymentPlanError


def create_app() -> FastAPI:
    application = FastAPI(
        title="会员空间平台 · CRM 回款期次",
        version="1.0.0",
        description="回款期次异常检查、合并、拆分与重编号",
    )
    application.include_router(router)

    @application.exception_handler(PaymentPlanError)
    async def _payment_plan_error(_request: Request, exc: PaymentPlanError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_payload())

    @application.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return application


app = create_app()
