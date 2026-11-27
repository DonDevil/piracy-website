# Expected results

Ground truth depends on the media collection of the machine, so snapshots are generated, not committed
(`*.json` in this directory is git-ignored). To store a reference snapshot for a crawler run:

```bash
curl -s -u admin:$ADMIN_PASSWORD -H 'Host: admin.filmhub.test' \
     http://127.0.0.1/api/ground-truth/export > tests/expected_results/ground_truth_seed12345.json
```

For a specific crawler session add `?session=<fhsid cookie value>`.
