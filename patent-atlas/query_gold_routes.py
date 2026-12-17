from fastapi import HTTPException

from query_gold import freeze_gold, score_gold


def register_query_gold_routes(app, ws):
    @app.post("/api/query/gold")
    def replace_gold(body: dict):
        try:
            rows = freeze_gold(body.get("rows"))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        with ws.transaction(("query_gold",)):
            ws.state["query_gold"] = rows
        return {"count": len(rows)}

    @app.post("/api/query/gold/score")
    def evaluate_gold(body: dict):
        with ws.lock:
            query = next((q for q in ws.state["queries"] if q["id"] == body.get("query_id")), None)
            if not query or not ws.state.get("query_gold"):
                raise HTTPException(404, "保存済みの検索式と固定評価セットが必要です。")
            return score_gold(query, ws.state["query_gold"], ws.state["patents"])
