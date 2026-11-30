import { useEffect, useState } from "react";
import { exportUrl, listJobs, sendCommand, startJob, uploadVideo } from "./api";
import OpenVideoDialog from "./components/OpenVideoDialog";
import TopBar from "./components/TopBar";
import VideoEditor from "./components/VideoEditor";
import { errorText, jobIdFromHash, useJob } from "./lib/useJob";
import type { Job, Method } from "./types";

export default function App() {
  const { job, busy, error, follow, run, receive } = useJob();
  const [method, setMethod] = useState<Method>("separate");
  const [review, setReview] = useState(true);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [projects, setProjects] = useState<Job[]>([]);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);

  // The job id lives in the URL hash, so a reload or a shared link opens the same job.
  useEffect(() => {
    const sync = () => {
      const id = jobIdFromHash(window.location.hash);
      void follow(id);
      if (id === null) setDialogOpen(true);
    };
    sync();
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, [follow]);

  useEffect(() => {
    if (dialogOpen) listJobs().then(setProjects, () => setProjects([]));
  }, [dialogOpen]);

  const open = (id: string) => {
    window.location.hash = encodeURIComponent(id);
    setDialogOpen(false);
  };

  const upload = async (file: File) => {
    setUploading(true);
    setUploadError(null);
    try {
      open((await uploadVideo(file)).id);
    } catch (e) {
      setUploadError(errorText(e));
      throw e;
    } finally {
      setUploading(false);
    }
  };

  const start = () => {
    if (!job) return;
    void run("start", () => startJob(job.id, job.silent ? "generate" : method, review)).then((next) => next && receive(next));
  };

  const exportMix = () => {
    if (!job) return;
    void run("export", async () => {
      receive(await sendCommand(job.id, { type: "render", include_residual_stem: false }));
      const link = document.createElement("a");
      link.href = exportUrl(job.id);
      link.download = "";
      link.click();
    });
  };

  return (
    <div className="app">
      <TopBar
        job={job}
        busy={busy}
        error={error}
        method={method}
        onMethodChange={setMethod}
        review={review}
        onReviewChange={setReview}
        onOpen={() => {
          setUploadError(null);
          setDialogOpen(true);
        }}
        onStart={start}
        onExport={exportMix}
      />
      {job ? <VideoEditor busy={busy} job={job} key={job.id} receive={receive} run={run} /> : <p className="empty-video">Open a video to start.</p>}
      <OpenVideoDialog
        open={dialogOpen}
        onClose={() => setDialogOpen(false)}
        onUpload={upload}
        uploading={uploading}
        uploadError={uploadError}
        projects={projects}
        onOpenJob={open}
      />
    </div>
  );
}
