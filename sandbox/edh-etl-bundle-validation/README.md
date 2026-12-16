# Validation sandbox: edh-etl-bundle-validation

**Never deploy this bundle.**

- `databricks.yml` is a copy of `enterprise-data-hub-dbx-de/databricks.yml`. Only `bundle.name` is changed
  (`edh-etl-bundle` to `edh-etl-bundle-validation`), so a read-only `bundle validate` cannot touch the real bundle.
- The jobs under `resources/jobs/` and the contracts under `src/data_contracts/` are synthetic samples. They use
  the real file layout and field names but contain no client data.
- CI runs every validation rule on this folder. The tests inject faults into a copy of it.
- When the source `databricks.yml` changes, copy it again and change only the bundle name.

Run the read-only check locally, which needs `databricks auth login`:

```bash
cd sandbox/edh-etl-bundle-validation && databricks bundle validate -t edh-test
```
