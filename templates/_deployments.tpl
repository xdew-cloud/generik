{{- /*
  The Deployments of the app, resolved, as a JSON list (one object per Deployment).

  `deployments` is a list. The first entry is the app: the Ingress, the OAuth2 client and the ServiceAccount are its,
  and the other entries take its image unless they name their own. An entry with no `name` is called <app>, one named x
  is called <app>-x (so a one-entry app is `api`, not `api-api`). At most one entry has no name, the names are unique.

  What every object holds: name (as written, or ""), object (the name of the Deployment and of its Service), container,
  component (app.kubernetes.io/component, "" for an app alone), selectByComponent (the selector holds the component:
  true for a named entry; the unnamed one is selected by the name of the app alone, as it always was), serviceAccount,
  secrets (the name of the Secret read with envFrom, "" for none), enableServiceLinks (null: the Kubernetes default),
  podAnnotations (of the pod template),
  securityContext (of the container), initContainers [{name, image, command, args, env, resources, securityContext}],
  env, image {repository, tag, pullPolicy}, imagePullSecret, replicas, port, portName, service {enabled, port},
  strategy, probes {readiness, liveness}, preStopSleep (seconds, 0 for none), resources, podSecurityContext, command, args, volumes and volumeMounts (in
  Kubernetes syntax) and claims [{name, size, storageClass, accessModes, volume}], the PersistentVolumeClaims the
  chart renders for the entry.
*/ -}}
{{- define "generik.deployments" -}}
{{- $app := include "generik.name" . -}}
{{- $list := .Values.deployments | default list -}}
{{- if not $list -}}
{{- fail "deployments: at least one entry is needed, the first is the app itself" -}}
{{- end -}}
{{- $first := index $list 0 -}}
{{- $multi := gt (len $list) 1 -}}
{{- $out := list -}}
{{- $objects := dict -}}
{{- $components := dict -}}
{{- $claimNames := dict -}}
{{- range $i, $d := $list -}}
{{- $name := dig "name" "" $d -}}
{{- $object := $app -}}
{{- if $name -}}
{{- $object = printf "%s-%s" $app $name -}}
{{- end -}}
{{- if hasKey $objects $object -}}
{{- fail (printf "deployments: the entry %d is also called %q: at most one entry has no name, and the names are unique" $i $object) -}}
{{- end -}}
{{- $_ := set $objects $object true -}}
{{- /* With several entries the unnamed one is "web", so that its Service does not select the pods of the others. */ -}}
{{- $component := $name -}}
{{- if and (not $name) $multi -}}
{{- $component = "web" -}}
{{- end -}}
{{- if $component -}}
{{- if hasKey $components $component -}}
{{- fail (printf "deployments: an entry is called %q, which is the component of the entry that has no name when there are several: give it another name" $component) -}}
{{- end -}}
{{- $_ := set $components $component true -}}
{{- end -}}

{{- /* An entry that has an image takes it whole; the others take the app's. */ -}}
{{- $image := $first.image -}}
{{- if hasKey $d "image" -}}
{{- $image = get $d "image" -}}
{{- end -}}
{{- $image = dict "repository" $image.repository "tag" $image.tag "pullPolicy" (dig "pullPolicy" "Always" $image) -}}
{{- $pullSecret := "pull-secret" -}}
{{- if hasKey $first "imagePullSecret" -}}
{{- $pullSecret = get $first "imagePullSecret" -}}
{{- end -}}
{{- if hasKey $d "imagePullSecret" -}}
{{- $pullSecret = get $d "imagePullSecret" -}}
{{- end -}}

{{- /* The client of the app is the first entry's. */ -}}
{{- $env := dig "env" list $d -}}
{{- if and (eq $i 0) $.Values.oauth2.enabled $.Values.oauth2.injectEnv -}}
{{- $secret := printf "%s-client-secrets" $app -}}
{{- $env = concat $env (list (dict "name" $.Values.oauth2.clientIdEnv "valueFrom" (dict "secretKeyRef" (dict "name" $secret "key" "CLIENT_ID"))) (dict "name" $.Values.oauth2.clientSecretEnv "valueFrom" (dict "secretKeyRef" (dict "name" $secret "key" "CLIENT_SECRET")))) -}}
{{- end -}}

{{- /* The port of the container; null for an entry that serves nothing (a worker). */ -}}
{{- $port := 3000 -}}
{{- if hasKey $d "port" -}}
{{- $port = get $d "port" -}}
{{- end -}}
{{- $portName := dig "portName" "http" $d -}}
{{- $service := dict "enabled" (dig "service" "enabled" true $d) "port" (dig "service" "port" 80 $d) -}}
{{- if and $service.enabled (not $port) -}}
{{- fail (printf "deployments: the entry %q has no port and a Service: give it a port, or service: {enabled: false}" $object) -}}
{{- end -}}

{{- /* A probe is a TCP probe on portName unless it names its own handler (httpGet, exec, grpc, tcpSocket); an
       httpGet with no port gets portName. A key set to null removes a default; a probe set to false or null is
       removed. */ -}}
{{- $probes := dict -}}
{{- $given := dig "probes" dict $d -}}
{{- range $kind, $defaults := (dict "readiness" (dict "initialDelaySeconds" 10 "timeoutSeconds" 5) "liveness" (dict "initialDelaySeconds" 15 "timeoutSeconds" 5)) -}}
{{- $g := dict -}}
{{- $off := false -}}
{{- if hasKey $given $kind -}}
{{- $g = get $given $kind -}}
{{- $off = not $g -}}
{{- end -}}
{{- if $off -}}
{{- $_ := set $probes $kind nil -}}
{{- else -}}
{{- $p := deepCopy $defaults -}}
{{- range $k, $v := $g -}}
{{- if kindIs "invalid" $v -}}
{{- $_ := unset $p $k -}}
{{- else -}}
{{- $_ := set $p $k $v -}}
{{- end -}}
{{- end -}}
{{- $handlers := pick $p "httpGet" "exec" "grpc" "tcpSocket" -}}
{{- if gt (len $handlers) 1 -}}
{{- fail (printf "deployments: the %s probe of the entry %q has more than one handler" $kind $object) -}}
{{- end -}}
{{- if not $handlers -}}
{{- if not $port -}}
{{- fail (printf "deployments: the entry %q has no port, so its %s probe needs a handler of its own (httpGet, exec, grpc) or false" $object $kind) -}}
{{- end -}}
{{- $_ := set $p "tcpSocket" (dict "port" $portName) -}}
{{- else if and (hasKey $p "httpGet") (not (hasKey $p.httpGet "port")) -}}
{{- $_ := set $p "httpGet" (merge (dict "port" $portName) $p.httpGet) -}}
{{- end -}}
{{- $_ := set $probes $kind $p -}}
{{- end -}}
{{- end -}}

{{- /* Seconds the container still serves once Kubernetes asks it to stop, while Traefik drops its address (it applies
       a change at most every 2 s): without them a request can reach a stopped pod and get a 502. null or 0: none. */ -}}
{{- $preStopSleep := 5 -}}
{{- if hasKey $d "preStopSleep" -}}
{{- $preStopSleep = get $d "preStopSleep" | default 0 -}}
{{- end -}}

{{- /* A volume is a Kubernetes volume with, besides, mountPath (and subPath, readOnly) for its mount and claim for a
       PersistentVolumeClaim that this chart renders and keeps. */ -}}
{{- $volumes := list -}}
{{- $mounts := list -}}
{{- $claims := list -}}
{{- range $v := (dig "volumes" list $d) -}}
{{- $source := omit $v "mountPath" "subPath" "readOnly" "claim" -}}
{{- if hasKey $v "claim" -}}
{{- if gt (len $source) 1 -}}
{{- fail (printf "deployments: the volume %q has a claim and another source: a claim is the whole source" $v.name) -}}
{{- end -}}
{{- $claim := get $v "claim" -}}
{{- $claimName := dig "name" (printf "%s-%s" $object $v.name) $claim -}}
{{- if hasKey $claimNames $claimName -}}
{{- fail (printf "deployments: two volumes ask for the claim %q" $claimName) -}}
{{- end -}}
{{- $_ := set $claimNames $claimName true -}}
{{- $source = dict "name" $v.name "persistentVolumeClaim" (dict "claimName" $claimName) -}}
{{- $claims = append $claims (dict "name" $claimName "volume" $v.name "size" $claim.size "storageClass" (dig "storageClass" "" $claim) "accessModes" (dig "accessModes" (list "ReadWriteOnce") $claim)) -}}
{{- end -}}
{{- $volumes = append $volumes $source -}}
{{- if hasKey $v "mountPath" -}}
{{- $mount := dict "name" $v.name "mountPath" $v.mountPath -}}
{{- if hasKey $v "subPath" -}}
{{- $_ := set $mount "subPath" (get $v "subPath") -}}
{{- end -}}
{{- if hasKey $v "readOnly" -}}
{{- $_ := set $mount "readOnly" (get $v "readOnly") -}}
{{- end -}}
{{- $mounts = append $mounts $mount -}}
{{- end -}}
{{- end -}}

{{- /* secrets: true reads <app>-secrets, a string names the Secret. */ -}}
{{- $secrets := dig "secrets" false $d -}}
{{- if kindIs "bool" $secrets -}}
{{- $secrets = ternary (printf "%s-secrets" $app) "" $secrets -}}
{{- end -}}

{{- $resources := dict "requests" (dict "cpu" (dig "resources" "requests" "cpu" "25m" $d) "memory" (dig "resources" "requests" "memory" "128Mi" $d)) "limits" (dict "memory" (dig "resources" "limits" "memory" "256Mi" $d)) -}}
{{- $securityContext := dig "securityContext" dict $d -}}

{{- /* An init container runs before the container, to its end (migrations...). It takes the image, the env, the
       Secret, the resources and the securityContext of its entry, unless it gives its own: a namespace LimitRange
       would otherwise give it a default that may be too small. */ -}}
{{- $inits := list -}}
{{- range $c := (dig "initContainers" list $d) -}}
{{- if eq $c.name ($name | default $app) -}}
{{- fail (printf "deployments: the init container %q of the entry %q has the name of its container" $c.name $object) -}}
{{- end -}}
{{- $cImage := $image -}}
{{- if hasKey $c "image" -}}
{{- $cImage = dict "repository" $c.image.repository "tag" $c.image.tag "pullPolicy" (dig "pullPolicy" "Always" $c.image) -}}
{{- end -}}
{{- $cResources := dict "requests" (dict "cpu" (dig "resources" "requests" "cpu" $resources.requests.cpu $c) "memory" (dig "resources" "requests" "memory" $resources.requests.memory $c)) "limits" (dict "memory" (dig "resources" "limits" "memory" $resources.limits.memory $c)) -}}
{{- $inits = append $inits (dict "name" $c.name "image" $cImage "command" (dig "command" list $c) "args" (dig "args" list $c) "env" (dig "env" $env $c) "resources" $cResources "securityContext" (dig "securityContext" $securityContext $c)) -}}
{{- end -}}

{{- $out = append $out (dict
    "name" $name
    "object" $object
    "container" ($name | default $app)
    "component" $component
    "selectByComponent" (ne $name "")
    "serviceAccount" (and (eq $i 0) $.Values.serviceAccount.create)
    "secrets" $secrets
    "enableServiceLinks" (dig "enableServiceLinks" nil $d)
    "podAnnotations" (dig "podAnnotations" dict $d)
    "securityContext" $securityContext
    "initContainers" $inits
    "env" $env
    "image" $image
    "imagePullSecret" $pullSecret
    "replicas" (dig "replicas" 1 $d)
    "port" $port
    "portName" $portName
    "service" $service
    "strategy" (dig "strategy" dict $d)
    "probes" $probes
    "preStopSleep" $preStopSleep
    "resources" $resources
    "podSecurityContext" (dig "podSecurityContext" dict $d)
    "command" (dig "command" list $d)
    "args" (dig "args" list $d)
    "volumes" $volumes
    "volumeMounts" $mounts
    "claims" $claims) -}}
{{- end -}}
{{- toJson $out -}}
{{- end }}

