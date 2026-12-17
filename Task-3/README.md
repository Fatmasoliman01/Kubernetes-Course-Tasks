# Task 3 & 4 — MySQL Read Replicas, RBAC, NetworkPolicy & Helm

## Overview

This task takes the Task 2 guestbook stack to production-grade shape across five pillars:

| Pillar | What was built |
|---|---|
| **Read/Write split** | `mysql-write` (1 replica, StatefulSet) handles writes; `mysql-read` (2 replicas, StatefulSet) handles reads via MySQL replication |
| **New image tag** | `webapp-api:task3`, `webapp-mysql-write:task3`, `webapp-mysql-read:task3` — ConfigMap updated to route `POST` → write host, `GET` → read host |
| **RBAC** | `dev-user`, authenticated via a client certificate (CSR API), with `get/list/watch` only inside `webapp-stack` |
| **NetworkPolicy** | MySQL only accepts traffic on port 3306 from `webapp-api` pods **and** from `mysql-read` pods (needed for replication) |
| **Helm** | Entire stack packaged as one chart (`helm/guestbook`) — installed, upgraded, and verified as a single release |

---

## Architecture

```
                    ┌─────────────┐
   POST /messages → │ webapp-api  │ → mysql-write-svc → mysql-write-0
   GET  /messages → │ (2 replicas)│ → mysql-read-svc  → mysql-read-0 / mysql-read-1
                    └─────────────┘         ▲
                                             │ replication
                                     mysql-write-0 (binlog)
```

- `mysql-write-0`: `server-id=1`, binary logging enabled (`log-bin=mysql-bin`), seeds a `replicator` user for replication.
- `mysql-read-0` / `mysql-read-1`: `server-id=2`, `read-only=1`, each configured with `CHANGE REPLICATION SOURCE TO ... SOURCE_HOST='mysql-write-svc'`.
- `webapp-api`: reads `MYSQL_WRITE_HOST` / `MYSQL_READ_HOST` from the ConfigMap and opens separate connections for writes vs. reads.

---

## Repository layout

```
Task-3/
├── api/
│   ├── Dockerfile
│   ├── main.py
│   └── requirements.txt
├── mysql-write/
│   ├── Dockerfile
│   ├── init.sql
│   └── write.cnf
├── mysql-read/
│   ├── Dockerfile
│   └── read.cnf
├── manifests/              # raw K8s manifests (pre-Helm reference)
│   ├── 01-namespace.yaml
│   ├── 02-secret.yaml
│   ├── 03-configmap.yaml
│   ├── 04-pv-write.yaml
│   ├── 05-pvc-write.yaml
│   ├── 06-mysql-write-statefulset.yaml
│   ├── 07-mysql-write-service.yaml
│   ├── 08-mysql-read-statefulset.yaml
│   ├── 09-mysql-read-service.yaml
│   ├── 10-webapp-deployment.yaml
│   ├── 11-webapp-service.yaml
│   ├── 12-ingress.yaml
│   ├── 13-serviceaccount.yaml
│   ├── 14-rbac-role.yaml
│   ├── 15-rbac-rolebinding.yaml
│   └── 16-networkpolicy.yaml
├── helm/
│   └── guestbook/
│       ├── Chart.yaml
│       ├── values.yaml
│       └── templates/      # same manifests, Helm-templated
├── dev-user.key / .crt / .csr
├── screenshots/
└── README.md
```

---

## Deploy

### 1. Build and load images

```bash
docker build -t webapp-api:task3 ./api
docker build -t webapp-mysql-write:task3 ./mysql-write
docker build -t webapp-mysql-read:task3 ./mysql-read

minikube image load webapp-api:task3
minikube image load webapp-mysql-write:task3
minikube image load webapp-mysql-read:task3
```

### 2. Install via Helm

```bash
helm lint helm/guestbook
helm install guestbook helm/guestbook -n webapp-stack --create-namespace
kubectl get pods -n webapp-stack -w
```

> **Note:** the `01-namespace.yaml` manifest is **not** included in `helm/guestbook/templates/` — Helm owns namespace creation via `--create-namespace`. Keeping both causes `invalid ownership metadata` on install.

### 3. Configure MySQL replication

Replication is started manually after the pods are `Running` (not automated in `init.sql`, since the replica user and replication start depend on the write server already being up):

```bash
kubectl exec -i -n webapp-stack mysql-read-0 -- mysql -u root -p"rootpassword123" -e "
CHANGE REPLICATION SOURCE TO
  SOURCE_HOST='mysql-write-svc',
  SOURCE_USER='replicator',
  SOURCE_PASSWORD='replicapassword',
  GET_SOURCE_PUBLIC_KEY=1;
START REPLICA;
"
```

Repeat for `mysql-read-1`. Confirm both threads are healthy:

```bash
kubectl exec -i -n webapp-stack mysql-read-0 -- mysql -u root -p"rootpassword123" \
  -e "SHOW REPLICA STATUS\G" | grep -E "Replica_IO_Running|Replica_SQL_Running"
```

Both must read `Yes`.

### 4. Create `dev-user` (certificate-based RBAC)

```bash
openssl genrsa -out dev-user.key 2048
openssl req -new -key dev-user.key -out dev-user.csr -subj "/CN=dev-user/O=developers"

kubectl apply -f dev-user-csr.yaml
kubectl certificate approve dev-user
kubectl get csr dev-user -o jsonpath='{.status.certificate}' | base64 -d > dev-user.crt

kubectl config set-credentials dev-user \
  --client-key=dev-user.key --client-certificate=dev-user.crt --embed-certs=true
kubectl config set-context dev-user-context \
  --cluster=minikube --namespace=webapp-stack --user=dev-user
```

---

## Verify

```bash
kubectl get pods -n webapp-stack
kubectl get statefulsets -n webapp-stack
kubectl get networkpolicy -n webapp-stack
kubectl get role,rolebinding -n webapp-stack
helm list -n webapp-stack
```

**Test the app (write → read path):**

```bash
INGRESS_IP=$(kubectl get ingress webapp-ingress -n webapp-stack \
  -o jsonpath='{.status.loadBalancer.ingress[0].ip}')

curl http://$INGRESS_IP/api/info

curl -X POST http://$INGRESS_IP/api/messages \
  -H "Content-Type: application/json" \
  -d '{"name": "MLOps Student", "message": "Task 3 & 4 verified!"}'

curl http://$INGRESS_IP/api/messages
```

**Test `dev-user` is read-only (must return `Forbidden`):**

```bash
kubectl --context=dev-user-context get pods -n webapp-stack        # allowed
kubectl --context=dev-user-context delete pod mysql-write-0 -n webapp-stack   # Forbidden ✅
```

---

## Issues hit during implementation (and the actual fixes)

| Symptom | Root cause | Fix |
|---|---|---|
| `GET /api/messages` returns `[]` while `POST` succeeds (`201`) | Reads go to `mysql-read`, which hadn't received the replicated rows yet | Confirmed via `SELECT * FROM messages` directly on `mysql-write-0` — data was there; replication just hadn't started |
| `Replica_IO_Running: Connecting`, error 2003 `Can't connect to mysql-write-svc` | The `NetworkPolicy` only allowed ingress from `app: webapp-api` — **not** from `mysql-read` pods, so replication traffic was blocked by our own policy | Added a second `from` rule to `mysql-allow-webapp-only` permitting `app: mysql-read` on port 3306 — baked into the Helm template so it survives every `helm upgrade` |
| `Replica_SQL_Running: No`, `Error 1396: Operation CREATE USER failed for 'guestbook'@'%'` | The binlog replays `CREATE USER` from the write server's init script, but the user already existed locally on the read replica (created independently) | `STOP REPLICA; SET GLOBAL sql_replica_skip_counter = 1; START REPLICA;` to skip the one conflicting statement, then confirmed data synced |
| `helm install` → `namespace "webapp-stack" ... cannot be imported into the current release` | `webapp-stack` namespace already existed from an earlier manual `kubectl apply`, without Helm's ownership annotations | `kubectl delete namespace webapp-stack` (full clean) before `helm install ... --create-namespace` |
| `mysql-write-0` stuck `Pending`, `FailedScheduling: pod has unbound immediate PersistentVolumeClaims` | `mysql-write-pv` (reclaim policy `Retain`) kept a stale `claimRef` pointing at the deleted namespace's PVC — `Retain` volumes are never auto-rebound | `kubectl patch pv mysql-write-pv -p '{"spec":{"claimRef": null}}'` to release the stale claim so the new PVC could bind |
| `webapp-api` pods restarting 3–4 times on fresh deploy | Expected — the app's startup `wait_for_db()` retries while `mysql-write-0` is still `Pending` during the PV issue above; once the PV bound, pods stabilized | No action needed beyond fixing the PV — the retry logic is by design |
| Data survives a full `helm uninstall` + reinstall | `mysql-write`'s `PersistentVolume` uses `hostPath` on `minikube-m02` with `Retain` policy — the underlying files on disk are untouched by `kubectl delete namespace` | Confirmed with `SELECT COUNT(*) FROM messages` after reinstall — all 11 rows intact |

---

## Screenshots checklist

Place in `screenshots/` and reference here:

1. `01-pods-running.png` — all pods `1/1 Running` / `2/2` for `mysql-read` StatefulSet
2. `02-statefulsets.png` — `kubectl get sts -n webapp-stack`
3. `03-networkpolicy.png` — both NetworkPolicies, including the `mysql-read` → `mysql-write` rule
4. `04-rbac-forbidden-test.png` — `dev-user` blocked from deleting a pod
5. `05-read-replica-messages.png` — `SELECT * FROM messages` on both `mysql-read-0` and `mysql-read-1` matching `mysql-write-0`
6. `06-helm-list-install.png` — `helm list -n webapp-stack` showing `STATUS: deployed`
7. `07-replica-status.png` — `SHOW REPLICA STATUS\G` with `Replica_IO_Running: Yes` / `Replica_SQL_Running: Yes` on both replicas
