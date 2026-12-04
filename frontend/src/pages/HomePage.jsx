// src/pages/HomePage.jsx — commit 4 wiring (POST /api/jobs)
//
// The proto HomePage owns its form state (input/template/model/tools/...).
// We supply an `onGenerate({input, template, model, ...})` callback that
// submits to /api/jobs and then navigates to the new result page.
//
// Template id mapping (frontend ui slug → backend tplType enum):
//   'map'        → 'panorama'    (panoramic knowledge map)
//   'concept'    → 'panorama'    (uses templates/template.html DATA structure)
//   'impl'       → 'apidoc'      (implementation spec)
//   'enterprise' → 'enterprise'  (company investigation)
// Backend whitelist: {report, panorama, apidoc, disclosure, enterprise}.
// 'disclosure' is unused by the proto's 4 buttons but valid if added later.

import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import api from '../api/client.js';
import { useApi } from '../hooks/useApi.jsx';
import { HomePage as ProtoHomePage } from '../_proto_jsx/app-core.jsx';
import { buildJobPayload, flattenSourceModels, formatApiErrorMessage } from '../utils/homeAdapters.js';

export default function HomePage() {
  const navigate = useNavigate();
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState(null);
  const { data: sourcesData, loading: sourcesLoading, error: sourcesError, refetch: refetchSources } = useApi(() => api.get('/sources').then((r) => r.data), []);
  const [sourcesRetryCount, setSourcesRetryCount] = useState(0);
  const models = useMemo(() => flattenSourceModels(sourcesData), [sourcesData]);

  useEffect(() => {
    if (sourcesLoading || models.length > 0 || sourcesRetryCount >= 3) return undefined;
    const timer = window.setTimeout(() => {
      setSourcesRetryCount((count) => count + 1);
      refetchSources();
    }, 600 * (sourcesRetryCount + 1));
    return () => window.clearTimeout(timer);
  }, [sourcesLoading, models.length, sourcesRetryCount, refetchSources]);

  async function parseContractFiles(files = []) {
    const out = [];
    for (const file of Array.from(files || [])) {
      const formData = new FormData();
      formData.append('file', file);
      const { data } = await api.post('/jobs/parse-document', formData);
      out.push({ name: data.filename || file.name, text: data.text || '' });
    }
    return out;
  }

  async function handleGenerate(form) {
    setSubmitError(null);
    setSubmitting(true);
    try {
      const parsedFiles = form.template === 'contract' ? await parseContractFiles(form.files) : [];
      const payload = form.template === 'contract'
        ? await buildJobPayload({ ...form, parsedFiles })
        : await buildJobPayload(form);
      const { data } = await api.post('/jobs', payload);
      navigate(`/result/job-${data.jobId}`);
    } catch (err) {
      setSubmitError(formatApiErrorMessage(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <ProtoHomePage
      navigate={navigate}
      onGenerate={handleGenerate}
      submitting={submitting}
      submitError={submitError}
      models={models}
      modelsLoading={sourcesLoading}
      modelsError={sourcesError}
    />
  );
}
