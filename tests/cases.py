#!/usr/bin/env python3
"""Render the cases of tests/cases and check what the old charts do not show: several hosts with their own middleware,
several Deployments (names, selectors, claims), the strategy, settings read from another Secret, an app with no host,
and what the chart refuses.

usage: cases.py
"""
import copy, os, subprocess, sys, tempfile, yaml

HERE = os.path.dirname(os.path.abspath(__file__))
CHART = os.path.dirname(HERE)
failed = []


def helm(case_file, namespace="ns"):
    return subprocess.run(["helm", "template", "x", CHART, "-n", namespace, "-f", case_file], capture_output=True, text=True)


def render(case, namespace="ns"):
    out = helm(f"{HERE}/cases/{case}.values.yaml", namespace)
    if out.returncode:
        sys.exit(out.stderr)
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(out.stdout) if d}


def refused(label, change, message):
    """Render the `deployments` case with `change` applied to its values: helm must fail and say `message`."""
    values = yaml.safe_load(open(f"{HERE}/cases/deployments.values.yaml"))
    values = change(copy.deepcopy(values))
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as f:
        yaml.safe_dump(values, f)
        f.flush()
        out = helm(f.name)
    check(f"refused: {label}", out.returncode != 0 and message in out.stderr)
    if out.returncode == 0 or message not in out.stderr:
        print("          stderr:", out.stderr.strip()[:300])


def check(label, ok):
    print(("ok      " if ok else "FAILED  ") + label)
    if not ok:
        failed.append(label)


hosts = render("hosts")
check("the main Ingress holds the main host and the plain extra host, not the ones with a middleware",
      hosts[("Ingress", "shop")]["spec"]["tls"][0]["hosts"] == ["shop.example.org", "www.shop.example.org"]
      and [r["host"] for r in hosts[("Ingress", "shop")]["spec"]["rules"]] == ["shop.example.org", "www.shop.example.org"])
check("a host with a name gets <app>-<name>: a Middleware, an Ingress, a certificate",
      hosts[("Middleware", "shop-api")]["spec"] == {"stripPrefix": {"prefixes": ["/api"]}}
      and hosts[("Ingress", "shop-api")]["spec"]["tls"][0]["secretName"] == "shop-api-tls"
      and hosts[("Ingress", "shop-api")]["metadata"]["annotations"]["traefik.ingress.kubernetes.io/router.middlewares"] == "ns-shop-api@kubernetescrd")
check("a host with no name is named after its dots as hyphens",
      hosts[("Middleware", "shop-old-shop-example-org")]["spec"]["replacePathRegex"] == {"regex": "^/v1/(.*)", "replacement": "/$1"}
      and ("Ingress", "shop-old-shop-example-org") in hosts)
check("every host has a DNS record",
      sorted(n for k, n in hosts if k == "DNSRecord") == ["api-shop-example-org", "old-shop-example-org", "shop-example-org", "www-shop-example-org"])
check("each own Ingress routes / to the Service of the app",
      all(hosts[("Ingress", n)]["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"] == {"name": "shop", "port": {"name": "http"}}
          for n in ("shop-api", "shop-old-shop-example-org")))
check("an app of one entry has no component and is selected by its name alone",
      hosts[("Deployment", "shop")]["spec"]["selector"]["matchLabels"] == {"app.kubernetes.io/name": "shop"}
      and "app.kubernetes.io/component" not in hosts[("Deployment", "shop")]["spec"]["template"]["metadata"]["labels"]
      and hosts[("Service", "shop")]["spec"]["selector"] == {"app.kubernetes.io/name": "shop"}
      and not [k for k in hosts if k[0] == "PersistentVolumeClaim"])

c = render("deployments")
app, worker, queue = c[("Deployment", "jobs")], c[("Deployment", "jobs-worker")], c[("Deployment", "jobs-queue")]
check("the entry with no name is the app: its pods and its Service also carry component web, its selector is the name alone",
      app["spec"]["selector"]["matchLabels"] == {"app.kubernetes.io/name": "jobs"}
      and app["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/component"] == "web"
      and c[("Service", "jobs")]["spec"]["selector"] == {"app.kubernetes.io/name": "jobs", "app.kubernetes.io/component": "web"}
      and app["spec"]["template"]["spec"]["containers"][0]["name"] == "jobs")
check("an entry with a name is called <app>-<name> and selected by name and component",
      worker["spec"]["selector"]["matchLabels"] == {"app.kubernetes.io/name": "jobs", "app.kubernetes.io/component": "worker"}
      and c[("Service", "jobs-worker")]["spec"]["selector"] == worker["spec"]["selector"]["matchLabels"]
      and worker["spec"]["template"]["spec"]["containers"][0]["name"] == "worker")
wc = worker["spec"]["template"]["spec"]["containers"][0]
check("an entry inherits the image and the pull secret of the first, and has its own defaults",
      wc["image"] == "ghcr.io/example/jobs:2.0.0" and wc["ports"] == [{"name": "http", "containerPort": 3000}]
      and worker["spec"]["template"]["spec"]["imagePullSecrets"] == [{"name": "pull-secret"}]
      and wc["resources"] == {"requests": {"cpu": "25m", "memory": "128Mi"}, "limits": {"memory": "256Mi"}}
      and wc["readinessProbe"] == {"tcpSocket": {"port": "http"}, "initialDelaySeconds": 10, "timeoutSeconds": 5}
      and wc["env"] == [{"name": "MODE", "value": "worker"}] and worker["spec"]["replicas"] == 1
      and c[("Service", "jobs-worker")]["spec"]["ports"] == [{"name": "http", "protocol": "TCP", "port": 80, "targetPort": "http"}])
check("an entry can name its own image, port and Service",
      queue["spec"]["template"]["spec"]["containers"][0]["image"] == "redis:7-alpine"
      and queue["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]["tcpSocket"]["port"] == "redis"
      and queue["metadata"]["labels"]["app.kubernetes.io/version"] == "7-alpine"
      and c[("Service", "jobs-queue")]["spec"]["ports"][0] == {"name": "redis", "protocol": "TCP", "port": 6379, "targetPort": "redis"})
check("an entry can have no Service and no replica",
      ("Service", "jobs-internal") not in c and c[("Deployment", "jobs-internal")]["spec"]["replicas"] == 0)
check("Recreate carries no rollingUpdate, a rolling update keeps a zero",
      app["spec"]["strategy"] == {"type": "Recreate"}
      and queue["spec"]["strategy"] == {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 0}})
check("the Service of the first entry listens on its service.port, and the Ingress routes to it",
      c[("Service", "jobs")]["spec"]["ports"][0]["port"] == 8080
      and c[("Ingress", "jobs")]["spec"]["rules"][0]["http"]["paths"][-1]["backend"]["service"] == {"name": "jobs", "port": {"name": "http"}})

n = render("named")
web, cache = n[("Deployment", "docs-web")], n[("Deployment", "docs-cache")]
check("every entry named: docs-web, docs-collaboration, docs-cache, each selected by its component",
      sorted(k[1] for k in n if k[0] == "Deployment") == ["docs-cache", "docs-collaboration", "docs-web"]
      and web["spec"]["selector"]["matchLabels"] == {"app.kubernetes.io/name": "docs", "app.kubernetes.io/component": "web"}
      and n[("Service", "docs-web")]["spec"]["selector"] == web["spec"]["selector"]["matchLabels"]
      and ("Service", "docs") not in n)
paths = n[("Ingress", "docs")]["spec"]["rules"][0]["http"]["paths"]
check("a path names an entry (docs-collaboration) or any other Service as written, and / goes to the first entry",
      [(p["path"], p["backend"]["service"]["name"]) for p in paths]
      == [("/collaboration", "docs-collaboration"), ("/self-service", "kratos-public"), ("/", "docs-web")])
claim = n[("PersistentVolumeClaim", "docs-web-uploads")]
check("a claim with no name is called <object>-<volume>, takes the default class and ReadWriteOnce",
      claim["spec"] == {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "5Gi"}}})
fast = n[("PersistentVolumeClaim", "docs-cache")]
check("a claim can name itself and choose its class, size and access modes",
      fast["spec"] == {"accessModes": ["ReadWriteMany"], "storageClassName": "fast", "resources": {"requests": {"storage": "1Gi"}}})
check("a claim is never pruned by ArgoCD nor deleted with the Application, and Helm keeps it",
      all(x["metadata"]["annotations"] == {"argocd.argoproj.io/sync-options": "Prune=false,Delete=false", "helm.sh/resource-policy": "keep"}
          for x in (claim, fast)))
cspec = cache["spec"]["template"]["spec"]
check("the pod mounts the claim, with its subPath, and a volume that is not a claim stays as written",
      web["spec"]["template"]["spec"]["volumes"] == [{"name": "uploads", "persistentVolumeClaim": {"claimName": "docs-web-uploads"}}]
      and web["spec"]["template"]["spec"]["containers"][0]["volumeMounts"] == [{"name": "uploads", "mountPath": "/data"}]
      and cspec["volumes"] == [{"name": "data", "persistentVolumeClaim": {"claimName": "docs-cache"}}, {"name": "tmp", "emptyDir": {}}]
      and cspec["containers"][0]["volumeMounts"] == [{"name": "data", "mountPath": "/cache", "subPath": "docs"}, {"name": "tmp", "mountPath": "/tmp"}]
      and "imagePullSecrets" not in cspec)

m = render("middlewares")
check("a middleware is a Middleware of the namespace of the release, or written as is when it has an @, in the order given",
      m[("Ingress", "wiki")]["metadata"]["annotations"]["traefik.ingress.kubernetes.io/router.middlewares"]
      == "ns-auth-proxy-errors@kubernetescrd,ns-auth-proxy@kubernetescrd,other-ns-limit@kubernetescrd")
check("the middlewares are on the one Ingress of the app, which keeps its paths",
      sorted(k[1] for k in m if k[0] == "Ingress") == ["wiki"]
      and [p["path"] for p in m[("Ingress", "wiki")]["spec"]["rules"][0]["http"]["paths"]] == ["/static", "/"])
check("an app with no middleware has no middlewares annotation",
      "traefik.ingress.kubernetes.io/router.middlewares" not in c[("Ingress", "jobs")]["metadata"]["annotations"])

b = render("secretenv")
env = b[("Deployment", "bridge")]["spec"]["template"]["spec"]["containers"][0]["env"]
check("env passes a key of another Secret, optional, and keeps the order",
      [e["name"] for e in env] == ["MODE", "APP_ID", "APP_KEY", "RESYNC_SECONDS"]
      and env[1]["valueFrom"] == {"secretKeyRef": {"name": "bridge-app", "key": "appId", "optional": True}}
      and env[3] == {"name": "RESYNC_SECONDS", "value": "3600"})
check("the rules of the ClusterRole reach a resource and its status, in the order given",
      [(r["resources"], r["verbs"]) for r in b[("ClusterRole", "bridge")]["rules"]]
      == [(["versions"], ["get", "list", "create", "delete"]), (["versions/status"], ["get", "patch"])]
      and b[("ClusterRoleBinding", "bridge")]["subjects"][0]["name"] == "bridge"
      and b[("Deployment", "bridge")]["spec"]["template"]["spec"]["serviceAccountName"] == "bridge")


def two_unnamed(v):
    v["deployments"].append({"image": {"repository": "x", "tag": "1"}})
    return v


def same_name(v):
    v["deployments"].append({"name": "worker"})
    return v


def web_taken(v):
    v["deployments"].append({"name": "web"})
    return v


def claim_and_source(v):
    v["deployments"][0]["volumes"] = [{"name": "d", "emptyDir": {}, "claim": {"size": "1Gi"}}]
    return v


def same_claim(v):
    claim = {"name": "shared", "size": "1Gi"}
    v["deployments"][0]["volumes"] = [{"name": "a", "claim": claim}, {"name": "b", "claim": claim}]
    return v


def no_deployment(v):
    v["deployments"] = []
    return v


def no_image(v):
    del v["deployments"][0]["image"]
    return v


def flat(v):
    v["image"] = v["deployments"][0]["image"]
    return v


def other_without_tag(v):
    v["deployments"][1]["image"] = {"repository": "redis"}
    return v


def claim_without_size(v):
    v["deployments"][0]["volumes"] = [{"name": "a", "claim": {}}]
    return v


refused("two entries with no name", two_unnamed, "at most one entry has no name")
refused("the same name twice", same_name, "also called")
refused("a name that is the component of the unnamed entry", web_taken, "give it another name")
refused("a claim next to another volume source", claim_and_source, "a claim is the whole source")
refused("two volumes for one claim", same_claim, "two volumes ask for the claim")
refused("an app with no Deployment", no_deployment, "deployments")
refused("a first entry with no image", no_image, "image")
refused("the flat shape of generik 0.1 (image at the top)", flat, "image")
refused("an entry's own image with no tag", other_without_tag, "tag")
refused("a claim with no size", claim_without_size, "size")


def oauth2_client(scope=None):
    """The OAuth2Client of the console test app, with oauth2.scope replaced when `scope` is given."""
    values = yaml.safe_load(open(f"{HERE}/apps/console.values.yaml"))
    if scope is not None:
        values["oauth2"]["scope"] = scope
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as f:
        yaml.safe_dump(values, f)
        f.flush()
        out = helm(f.name)
    if out.returncode:
        sys.exit(out.stderr)
    return next(d for d in yaml.safe_load_all(out.stdout) if d and d["kind"] == "OAuth2Client")["spec"]


default_scope = oauth2_client()
check("the scope string becomes scopeArray, without the deprecated scope",
      default_scope.get("scopeArray") == ["openid", "email", "profile", "groups", "offline_access"] and "scope" not in default_scope)
check("extra spaces in the scope string make no empty entry",
      oauth2_client("  openid   email ").get("scopeArray") == ["openid", "email"])
check("an empty scope leaves scopeArray out", "scopeArray" not in oauth2_client("") and "scope" not in oauth2_client(""))


def pre_stop(**sleeps):
    """The preStop of each Deployment of the `deployments` case, with preStopSleep set on the entries named in `sleeps`
    (the unnamed first entry is `app`)."""
    values = yaml.safe_load(open(f"{HERE}/cases/deployments.values.yaml"))
    for entry in values["deployments"]:
        name = entry.get("name", "app")
        if name in sleeps:
            entry["preStopSleep"] = sleeps[name]
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as f:
        yaml.safe_dump(values, f)
        f.flush()
        out = helm(f.name)
    if out.returncode:
        sys.exit(out.stderr)
    return {d["metadata"]["name"]: d["spec"]["template"]["spec"]["containers"][0].get("lifecycle")
            for d in yaml.safe_load_all(out.stdout) if d and d["kind"] == "Deployment"}


sleep5 = {"preStop": {"sleep": {"seconds": 5}}}
check("every Deployment waits 5 s before it stops, Recreate included",
      pre_stop() == {"jobs": sleep5, "jobs-worker": sleep5, "jobs-queue": sleep5, "jobs-internal": sleep5})
check("preStopSleep sets the wait of its entry only",
      pre_stop(worker=12) == {"jobs": sleep5, "jobs-worker": {"preStop": {"sleep": {"seconds": 12}}}, "jobs-queue": sleep5, "jobs-internal": sleep5})
check("preStopSleep 0 or null removes the wait",
      pre_stop(app=0, queue=None) == {"jobs": None, "jobs-worker": sleep5, "jobs-queue": None, "jobs-internal": sleep5})


def long_sleep(v):
    v["deployments"][0]["preStopSleep"] = 30
    return v


refused("a preStopSleep past the 30 s grace period", long_sleep, "preStopSleep")

p = render("probes")
api_c = p[("Deployment", "api")]["spec"]["template"]["spec"]["containers"][0]
worker_c = p[("Deployment", "api-worker")]["spec"]["template"]["spec"]["containers"][0]
cron_c = p[("Deployment", "api-cron")]["spec"]["template"]["spec"]["containers"][0]
check("an httpGet probe replaces the TCP one, gets portName, keeps its headers and the other defaults",
      api_c["readinessProbe"] == {"httpGet": {"path": "/up", "port": "http", "httpHeaders": [{"name": "Host", "value": "api.internal"}]},
                                  "initialDelaySeconds": 20, "timeoutSeconds": 5})
check("an httpGet probe keeps a port of its own", api_c["livenessProbe"]["httpGet"] == {"path": "/health", "port": 9090})
check("an entry with no port has no port, no Service and, with false or null, no probe",
      "ports" not in worker_c and "readinessProbe" not in worker_c and "livenessProbe" not in worker_c
      and ("Service", "api-worker") not in p)
check("an exec probe needs no port", cron_c["livenessProbe"] == {"exec": {"command": ["cat", "/tmp/alive"]}, "initialDelaySeconds": 15, "timeoutSeconds": 5}
      and "readinessProbe" not in cron_c)


def portless(**entry):
    def change(v):
        v["deployments"][1].update({"port": None, **entry})
        return v
    return change


refused("an entry with no port and a Service", portless(), "has no port and a Service")
refused("an entry with no port and a TCP probe", portless(service={"enabled": False}), "needs a handler of its own")


def two_handlers(v):
    v["deployments"][0]["probes"] = {"liveness": {"httpGet": {"path": "/"}, "exec": {"command": ["true"]}}}
    return v


refused("a probe with two handlers", two_handlers, "more than one handler")

pod = render("pod")
spec = {n: pod[("Deployment", n)]["spec"]["template"]["spec"] for n in ("shop", "shop-api", "shop-worker")}
check("secrets names a Secret of its own, true reads <app>-secrets",
      [spec[n]["containers"][0]["envFrom"] for n in spec]
      == [[{"secretRef": {"name": "shop-web-secrets"}}], [{"secretRef": {"name": "shop-api-secrets"}}], [{"secretRef": {"name": "shop-secrets"}}]])
check("enableServiceLinks is written when it is given, left to Kubernetes otherwise",
      spec["shop"]["enableServiceLinks"] is False and spec["shop-api"]["enableServiceLinks"] is True
      and "enableServiceLinks" not in spec["shop-worker"])
pods = {n: pod[("Deployment", n)]["spec"]["template"]["metadata"] for n in ("shop", "shop-api")}
check("podAnnotations are the pod's, and only of the entry that gives them",
      pods["shop"]["annotations"] == {"checksum/config": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"}
      and "annotations" not in pods["shop-api"])


def numeric_annotation(v):
    v["deployments"][0]["podAnnotations"] = {"revision": 3}
    return v


refused("a pod annotation that is not a string", numeric_annotation, "podAnnotations")
check("securityContext is the container's, podSecurityContext the pod's",
      spec["shop-worker"]["containers"][0]["securityContext"]["readOnlyRootFilesystem"] is True
      and spec["shop-worker"]["securityContext"] == {"runAsNonRoot": True, "runAsUser": 10001}
      and "securityContext" not in spec["shop"]["containers"][0])

init = render("init")[("Deployment", "medusa")]["spec"]["template"]["spec"]["initContainers"]
check("an init container takes the image, env, Secret, resources and securityContext of its entry",
      init[0] == {"name": "migrate", "image": "ghcr.io/example/medusa:2.0.0", "imagePullPolicy": "Always",
                  "command": ["npm", "run", "predeploy"], "env": [{"name": "NODE_ENV", "value": "production"}],
                  "envFrom": [{"secretRef": {"name": "medusa-secrets"}}], "securityContext": {"allowPrivilegeEscalation": False},
                  "resources": {"requests": {"cpu": "100m", "memory": "512Mi"}, "limits": {"memory": "1Gi"}}})
check("an init container that gives its own keeps them, and the cpu of its entry",
      init[1]["image"] == "busybox:1.37" and init[1]["imagePullPolicy"] == "IfNotPresent" and "env" not in init[1]
      and "securityContext" not in init[1]
      and init[1]["resources"] == {"requests": {"cpu": "100m", "memory": "16Mi"}, "limits": {"memory": "32Mi"}})


def init_named_as_container(v):
    v["deployments"][1]["initContainers"] = [{"name": "worker"}]
    return v


refused("an init container with the name of its container", init_named_as_container, "has the name of its container")

cl = render("clients")
hydra_admin = {"url": "http://hydra-admin.iam.svc.cluster.local", "port": 4445, "endpoint": "/admin/clients"}
check("the client of the app has its post-logout redirect and its Hydra",
      cl[("OAuth2Client", "shop")]["spec"]["postLogoutRedirectUris"] == ["https://shop.example.org/"]
      and cl[("OAuth2Client", "shop")]["spec"]["redirectUris"] == ["https://shop.example.org/auth/callback"]
      and cl[("OAuth2Client", "shop")]["spec"]["hydraAdmin"] == hydra_admin)
admin_client = cl[("OAuth2Client", "shop-admin")]["spec"]
check("an extra client is <app>-<name>, takes what it does not give and clears what it gives empty",
      admin_client["clientName"] == "Shop - Admin" and admin_client["secretName"] == "shop-admin-client-secrets"
      and admin_client["redirectUris"] == ["https://shop.example.org/backoffice/login?auth_provider=hydra-admin"]
      and "postLogoutRedirectUris" not in admin_client and admin_client["grantTypes"] == ["authorization_code"]
      and admin_client["scopeArray"] == ["openid", "email", "profile"] and admin_client["hydraAdmin"] == hydra_admin)
check("injectEnv false adds no credentials to the first entry",
      "env" not in cl[("Deployment", "shop")]["spec"]["template"]["spec"]["containers"][0])
check("an app with no post-logout redirect and no Hydra of its own writes neither",
      not {"postLogoutRedirectUris", "hydraAdmin"} & set(oauth2_client()))


def post_logout_without_host(v):
    v["ingress"] = {}
    v["oauth2"] = {"enabled": True, "clientName": "Jobs", "redirectPaths": [], "extraClients": [{"name": "x", "postLogoutRedirectPaths": ["/"]}]}
    return v


refused("an extra client's post-logout redirect with no host", post_logout_without_host, "oauth2.postLogoutRedirectPaths needs ingress.host")

st = render("strip")
main_paths = [(x["path"], x["backend"]["service"]["name"]) for x in st[("Ingress", "shop")]["spec"]["rules"][0]["http"]["paths"]]
strip_ingress = st[("Ingress", "shop-strip")]
check("a path with stripPrefix leaves the Ingress of the app for one of its own",
      main_paths == [("/backoffice", "shop-api"), ("/", "shop")]
      and [(x["path"], x["backend"]["service"]["name"]) for x in strip_ingress["spec"]["rules"][0]["http"]["paths"]] == [("/api", "shop-api")])
check("the Ingress of the stripped paths uses the certificate of the app and runs the app's middlewares, then the strip",
      strip_ingress["spec"]["tls"] == [{"hosts": ["shop.example.org"], "secretName": "shop-tls"}]
      and "cert-manager.io/cluster-issuer" not in strip_ingress["metadata"]["annotations"]
      and strip_ingress["metadata"]["annotations"]["traefik.ingress.kubernetes.io/router.middlewares"] == "ns-auth@kubernetescrd,ns-shop-strip@kubernetescrd"
      and st[("Middleware", "shop-strip")]["spec"] == {"stripPrefix": {"prefixes": ["/api"]}})
check("an app with no stripped path has no strip Ingress or Middleware",
      not [k for k in hosts if k[1].endswith("-strip")])

internal = render("internal")
check("an app with no host has its Deployment, its Service and its client, and no Ingress or DNS record",
      sorted(internal) == [("Deployment", "worker"), ("OAuth2Client", "worker"), ("Service", "worker")]
      and "redirectUris" not in internal[("OAuth2Client", "worker")]["spec"])


def without_host(**ingress):
    def change(v):
        v["ingress"] = ingress
        return v
    return change


def redirect_without_host(v):
    v["ingress"] = {}
    v["oauth2"] = {"enabled": True, "clientName": "Jobs"}
    return v


refused("an extra path with no host", without_host(extraPaths=[{"path": "/x", "service": "worker", "port": 80}]),
        "ingress.extraPaths needs ingress.host")
refused("an extra host with no host", without_host(extraHosts=["www.jobs.example.org"]), "ingress.extraHosts needs ingress.host")
refused("a middleware with no host", without_host(middlewares=["auth"]), "ingress.middlewares needs ingress.host")
refused("a redirect URI with no host", redirect_without_host, "oauth2.redirectPaths needs ingress.host")

sys.exit(1 if failed else 0)
