import type { RefObject } from "react";
import Icon from "./Icon";

interface StageProps {
  videoSrc: string;
  duration: number;
  time: number;
  isPlaying: boolean;
  onTogglePlay: () => void;
  onSeek: (time: number) => void;
  videoRef: RefObject<HTMLVideoElement | null>;
}

export default function Stage({ videoSrc, duration, time, isPlaying, onTogglePlay, onSeek, videoRef }: StageProps) {
  return (
    <>
      <div className="stage-view">
        <div className="video-box">
          <video ref={videoRef} src={videoSrc} muted playsInline preload="auto" onClick={onTogglePlay} />
        </div>
      </div>
      <div className="transport">
        <button aria-label={isPlaying ? "Pause video" : "Play video"} className="btn ico" onClick={onTogglePlay} type="button">
          <Icon name={isPlaying ? "pause" : "play"} />
        </button>
        <input
          aria-label="Position"
          aria-valuetext={`${time.toFixed(2)} seconds`}
          max={duration}
          min="0"
          onChange={(event) => onSeek(Number(event.target.value))}
          step="0.01"
          type="range"
          value={time}
        />
        <span className="time">{`${time.toFixed(2)} s / ${duration.toFixed(2)} s`}</span>
      </div>
    </>
  );
}
