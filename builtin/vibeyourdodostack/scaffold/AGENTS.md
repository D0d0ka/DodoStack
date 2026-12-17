# Service development

- Use shared DodoStack identity, CSRF, explicit service administration permissions and account-scoped queries.
- Keep imports lazy: importing the service must not initialize data, start workers or contact external services.
- Append SQLite migrations and preserve manifest backup destinations when updating a service.
- Keep secrets, databases, configuration and media outside source control and declare persistent storage in service.json.
- Keep the README, configuration examples and isolated checks aligned with source changes.
- Run generated code only through the isolated check tool, never on the DodoStack host.
