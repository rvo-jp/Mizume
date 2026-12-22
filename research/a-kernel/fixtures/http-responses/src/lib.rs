#[cfg(test)]
mod tests {
    use std::collections::BTreeMap;

    use axum::{
        Json, Router,
        body::{Body, to_bytes},
        extract::DefaultBodyLimit,
        http::{Request, StatusCode, header::CONTENT_TYPE},
        response::{IntoResponse, Response as HttpResponse},
    };
    use serde::{Deserialize, Serialize};
    use serde_json::{Value, json};
    use tower::ServiceExt;
    use utoipa::{
        IntoResponses, PartialSchema, ToSchema,
        openapi::{Content, OpenApi, RefOr, Response, ResponseBuilder},
    };
    use utoipa_axum::{router::OpenApiRouter, routes};

    #[derive(Deserialize, Serialize, ToSchema)]
    struct Report {
        limit: u16,
    }

    #[derive(Serialize, ToSchema)]
    struct RuleError {
        code: &'static str,
    }

    impl RuleError {
        const STATUS: StatusCode = StatusCode::UNPROCESSABLE_ENTITY;
    }

    impl IntoResponse for RuleError {
        fn into_response(self) -> HttpResponse {
            (Self::STATUS, Json(self)).into_response()
        }
    }

    impl IntoResponses for RuleError {
        fn responses() -> BTreeMap<String, RefOr<Response>> {
            BTreeMap::from([(
                Self::STATUS.as_str().to_owned(),
                ResponseBuilder::new()
                    .description("The report policy rejected the limit.")
                    .content("application/json", Content::new(Some(Self::schema())))
                    .build()
                    .into(),
            )])
        }
    }

    fn apply_policy(report: Report) -> Result<Json<Report>, RuleError> {
        if report.limit == 0 {
            return Err(RuleError { code: "zero_limit" });
        }
        Ok(Json(report))
    }

    struct JsonInputErrors;

    impl IntoResponses for JsonInputErrors {
        fn responses() -> BTreeMap<String, RefOr<Response>> {
            BTreeMap::from([(
                "422".to_owned(),
                ResponseBuilder::new()
                    .description("The JSON body did not match the input type.")
                    .content("text/plain", Content::new(Some(String::schema())))
                    .build()
                    .into(),
            )])
        }
    }

    // Both phases declare the same status. Their bodies have distinct media types.
    struct ReportErrors;

    fn compose_body_responses(
        phases: impl IntoIterator<Item = BTreeMap<String, RefOr<Response>>>,
    ) -> Result<BTreeMap<String, RefOr<Response>>, &'static str> {
        let mut combined = BTreeMap::new();
        for (status, item) in phases.into_iter().flatten() {
            if status.parse::<StatusCode>().is_err() {
                return Err("expected an explicit HTTP status");
            }
            let RefOr::T(response) = item else {
                return Err("expected an inline response");
            };
            if !response.headers.is_empty()
                || !response.links.is_empty()
                || response.extensions.is_some()
                || response.content.is_empty()
            {
                return Err("the composition covers response bodies only");
            }
            let entry = combined.entry(status).or_insert_with(|| Response::new(""));
            if !entry.description.is_empty() {
                entry.description.push_str("\n\n");
            }
            entry.description.push_str(&response.description);
            for (media, content) in response.content {
                if !matches!(media.as_str(), "application/json" | "text/plain") {
                    return Err("expected an explicit fixture media type");
                }
                if entry.content.insert(media, content).is_some() {
                    return Err("two schemas under one media type need explicit composition");
                }
            }
        }
        Ok(combined
            .into_iter()
            .map(|(status, response)| (status, response.into()))
            .collect())
    }

    impl IntoResponses for ReportErrors {
        fn responses() -> BTreeMap<String, RefOr<Response>> {
            compose_body_responses([JsonInputErrors::responses(), RuleError::responses()]).unwrap()
        }
    }

    macro_rules! endpoint {
        ($handler:ident, $path:literal, $($errors:ident),+ $(,)?) => {
            #[utoipa::path(
                post,
                path = $path,
                request_body = Report,
                responses((status = 200, body = Report), $($errors),+)
            )]
            async fn $handler(Json(request): Json<Report>) -> Result<Json<Report>, RuleError> {
                apply_policy(request)
            }
        };
    }

    mod status_merge {
        use super::*;
        endpoint!(daily, "/daily", JsonInputErrors, RuleError);
        endpoint!(monthly, "/monthly", JsonInputErrors, RuleError);

        pub fn app() -> (Router, OpenApi) {
            OpenApiRouter::new()
                .routes(routes!(daily))
                .routes(routes!(monthly))
                .split_for_parts()
        }
    }

    mod media_merge {
        use super::*;
        endpoint!(daily, "/daily", ReportErrors);
        endpoint!(monthly, "/monthly", ReportErrors);

        pub fn registered() -> OpenApiRouter {
            OpenApiRouter::new()
                .routes(routes!(daily))
                .routes(routes!(monthly))
        }
    }

    async fn request(router: &Router, path: &str, body: &str) -> (StatusCode, String, Vec<u8>) {
        let request = Request::post(path)
            .header(CONTENT_TYPE, "application/json")
            .body(Body::from(body.to_owned()))
            .unwrap();
        let response = router.clone().oneshot(request).await.unwrap();
        let (parts, body) = response.into_parts();
        let media = parts.headers[CONTENT_TYPE]
            .to_str()
            .unwrap()
            .split(';')
            .next()
            .unwrap()
            .to_owned();
        let body = to_bytes(body, 1024).await.unwrap().to_vec();
        (parts.status, media, body)
    }

    fn run(test: impl std::future::Future<Output = ()>) {
        tokio::runtime::Builder::new_current_thread()
            .build()
            .unwrap()
            .block_on(test);
    }

    #[test]
    fn status_keyed_merge_drops_an_actual_media_type_on_both_routes() {
        run(async {
            let (router, openapi) = status_merge::app();
            let document = serde_json::to_value(openapi).unwrap();
            for path in ["/daily", "/monthly"] {
                let declared = document["paths"][path]["post"]["responses"]["422"]["content"]
                    .as_object()
                    .unwrap();
                let rejected = request(&router, path, r#"{"limit":"bad"}"#).await;
                let denied = request(&router, path, r#"{"limit":0}"#).await;
                assert_eq!(rejected.0, StatusCode::UNPROCESSABLE_ENTITY);
                assert_eq!(denied.0, StatusCode::UNPROCESSABLE_ENTITY);
                assert_eq!(rejected.1, "text/plain");
                assert_eq!(denied.1, "application/json");
                assert_eq!(declared.len(), 1);
                assert!(declared.contains_key(&denied.1));
                assert!(!declared.contains_key(&rejected.1));
            }
        });
    }

    #[test]
    fn one_shared_body_contract_covers_both_routes_and_returns_the_same_responses() {
        run(async {
            let (router, openapi) = media_merge::registered().split_for_parts();
            let (ordinary, _) = status_merge::app();
            let document = serde_json::to_value(openapi).unwrap();
            for path in ["/daily", "/monthly"] {
                let declared = document["paths"][path]["post"]["responses"]["422"]["content"]
                    .as_object()
                    .unwrap();
                assert_eq!(declared.len(), 2);
                assert_eq!(declared["text/plain"]["schema"]["type"], "string");
                assert_eq!(
                    declared["application/json"]["schema"]["properties"]["code"]["type"],
                    "string"
                );
                for body in [r#"{"limit":"bad"}"#, r#"{"limit":0}"#, r#"{"limit":5}"#] {
                    let response = request(&router, path, body).await;
                    assert_eq!(response, request(&ordinary, path, body).await);
                    if response.0 == StatusCode::UNPROCESSABLE_ENTITY {
                        assert!(declared.contains_key(&response.1));
                        if response.1 == "application/json" {
                            assert_eq!(
                                serde_json::from_slice::<Value>(&response.2).unwrap(),
                                json!({"code": "zero_limit"})
                            );
                        }
                    }
                }
            }
        });
    }

    #[test]
    fn repeated_media_types_require_a_separate_composition_rule() {
        let merged = compose_body_responses([RuleError::responses(), RuleError::responses()]);
        assert!(matches!(
            merged,
            Err("two schemas under one media type need explicit composition")
        ));
    }

    #[test]
    fn a_route_layer_can_change_the_public_response_with_the_same_document() {
        run(async {
            let routes = media_merge::registered();
            let document = serde_json::to_value(routes.get_openapi()).unwrap();
            let (limited, openapi) = routes.layer(DefaultBodyLimit::max(8)).split_for_parts();
            assert_eq!(serde_json::to_value(openapi).unwrap(), document);
            let response = request(&limited, "/daily", r#"{"limit":5}"#).await;
            assert_eq!(response.0, StatusCode::PAYLOAD_TOO_LARGE);
            assert!(document["paths"]["/daily"]["post"]["responses"]["413"].is_null());
        });
    }
}
