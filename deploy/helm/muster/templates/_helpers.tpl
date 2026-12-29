{{- define "muster.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "muster.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name (include "muster.name" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "muster.labels" -}}
app.kubernetes.io/name: {{ include "muster.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: muster
{{- end -}}

{{- define "muster.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "muster.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "muster.image" -}}
{{ .Values.image.repository }}:{{ .Values.image.tag | default .Chart.AppVersion }}
{{- end -}}

{{/*
Refuse to install with development secrets in production. A chart that silently ships
"dev-only-change-me" into a regulated customer's cluster is worse than one that fails.
*/}}
{{- define "muster.validate" -}}
{{- if eq .Values.config.environment "production" -}}
{{- if not .Values.secrets.existingSecret -}}
{{- range $name := list "secretKey" "webhookSigningKey" "exportSigningKey" -}}
{{- $value := index $.Values.secrets $name -}}
{{- if or (not $value) (hasPrefix "dev-only" $value) -}}
{{- fail (printf "secrets.%s must be set (or use secrets.existingSecret) when config.environment is production" $name) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- if and (not .Values.database.url) (not .Values.database.existingSecret) -}}
{{- fail "database.url or database.existingSecret is required" -}}
{{- end -}}
{{- if .Values.config.docsEnabled -}}
{{- fail "config.docsEnabled publishes the API schema; disable it in production" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "muster.env" -}}
- name: MUSTER_ENVIRONMENT
  value: {{ .Values.config.environment | quote }}
- name: MUSTER_LOG_JSON
  value: {{ .Values.config.logJson | quote }}
- name: MUSTER_LOG_LEVEL
  value: {{ .Values.config.logLevel | quote }}
- name: MUSTER_CONSOLE_ENABLED
  value: {{ .Values.config.consoleEnabled | quote }}
- name: MUSTER_DOCS_ENABLED
  value: {{ .Values.config.docsEnabled | quote }}
- name: MUSTER_DRILLS_ENABLED
  value: {{ .Values.config.drillsEnabled | quote }}
- name: MUSTER_DRILL_RATE
  value: {{ .Values.config.drillRate | quote }}
- name: MUSTER_CARD_TTL
  value: {{ .Values.config.cardTtl | quote }}
- name: MUSTER_TWO_APPROVER_THRESHOLD
  value: {{ .Values.config.twoApproverThreshold | quote }}
- name: MUSTER_LOADED_WAGE_PER_HOUR
  value: {{ .Values.config.loadedWagePerHour | quote }}
- name: MUSTER_BREAKER_IDLE_CYCLES
  value: {{ .Values.config.breakerIdleCycles | quote }}
- name: MUSTER_MODEL_PROVIDER
  value: {{ .Values.config.modelProvider | quote }}
- name: MUSTER_DATABASE_POOL_SIZE
  value: {{ .Values.database.poolSize | quote }}
- name: MUSTER_REDIS_URL
  value: {{ .Values.redis.url | quote }}
{{- if .Values.config.otelExporterEndpoint }}
- name: MUSTER_OTEL_EXPORTER_ENDPOINT
  value: {{ .Values.config.otelExporterEndpoint | quote }}
{{- end }}
- name: MUSTER_DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ .Values.database.existingSecret | default (printf "%s-database" (include "muster.fullname" .)) }}
      key: {{ .Values.database.existingSecretKey }}
{{- $secretName := .Values.secrets.existingSecret | default (printf "%s-secrets" (include "muster.fullname" .)) }}
- name: MUSTER_SECRET_KEY
  valueFrom:
    secretKeyRef: { name: {{ $secretName }}, key: secretKey }
- name: MUSTER_WEBHOOK_SIGNING_KEY
  valueFrom:
    secretKeyRef: { name: {{ $secretName }}, key: webhookSigningKey }
- name: MUSTER_EXPORT_SIGNING_KEY
  valueFrom:
    secretKeyRef: { name: {{ $secretName }}, key: exportSigningKey }
- name: MUSTER_MODEL_UPSTREAM_API_KEY
  valueFrom:
    secretKeyRef:
      name: {{ $secretName }}
      key: modelUpstreamApiKey
      optional: true
{{- end -}}
