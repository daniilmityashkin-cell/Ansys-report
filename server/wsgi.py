"""Точка входа для uvicorn: server.wsgi:app"""
from .app import create_app

app = create_app()
app.state.recover()                 # незавершённые расчёты после перезапуска
app.state.start_reconciler(120)     # раз в 2 минуты сверять ожидающие платежи с провайдером
app.state.start_crm_sync(10)       # события сайта -> CRM (ASR_CRM_URL, ASR_CRM_TOKEN)
app.state.start_cleanup(6 * 3600)  # раз в 6 часов чистить старые временные файлы

