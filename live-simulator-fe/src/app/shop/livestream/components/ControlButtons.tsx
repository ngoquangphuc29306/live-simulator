import { useConnectionState, useLocalParticipant, useMediaDeviceSelect, useTrackVolume } from "@livekit/components-react";
import { ConnectionState } from "livekit-client";
import { useCallback, useState } from "react";
import { Button } from "@/components/ui/button";
import { Mic, MicOff, Video, VideoOff } from "lucide-react";

function InputSelect({kind, label, onError}: {kind: "audioinput" | "videoinput"; label: string; onError: (e: Error) => void}) {
  const { devices, activeDeviceId, setActiveMediaDevice } = useMediaDeviceSelect({kind, requestPermissions: false, onError});
  return <select aria-label={label} title={label} className="max-w-32 rounded border bg-white p-1 text-xs text-black"
    value={activeDeviceId || ""} onChange={e => setActiveMediaDevice(e.target.value).catch(onError)}>
    <option value="">{label}</option>
    {devices.filter(d => d.deviceId).map((d, i) => <option key={d.deviceId} value={d.deviceId}>{d.label || `${label} ${i+1}`}</option>)}
  </select>;
}

export function ControlButtons() {
  const { localParticipant, microphoneTrack, cameraTrack, isCameraEnabled, isMicrophoneEnabled } = useLocalParticipant();
  const connection = useConnectionState();
  const connected = connection === ConnectionState.Connected;
  const mic = connected && !!microphoneTrack?.track && isMicrophoneEnabled;
  const camera = connected && !!cameraTrack?.track && isCameraEnabled;
  const level = useTrackVolume(microphoneTrack?.audioTrack);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const failed = useCallback((e: Error) => setError(`Kiểm tra quyền truy cập thiết bị của trình duyệt, chọn lại thiết bị rồi thử lại. ${e.message}`), []);
  async function toggle(audio: boolean) {
    setBusy(true);
    setError("");
    try {
      if (audio) await localParticipant.setMicrophoneEnabled(!mic);
      else await localParticipant.setCameraEnabled(!camera);
    } catch (e) { failed(e instanceof Error ? e : new Error(String(e))); }
    finally { setBusy(false); }
  }
  return <div className="bg-zinc-900 px-3 py-2 text-white">
    <div className="flex flex-wrap items-center gap-2">
      <span role="status" className="text-xs">{connected ? "Đã kết nối LiveKit" : connection === ConnectionState.Disconnected ? "Đã ngắt kết nối" : "Đang kết nối LiveKit…"}</span>
      <Button disabled={!connected || busy} aria-pressed={mic} variant="secondary" onClick={() => toggle(true)}>
        {mic ? <Mic/> : <MicOff/>}{mic ? "Mic đang phát" : "Bật mic"}
      </Button>
      <InputSelect kind="audioinput" label="Microphone" onError={failed}/>
      <meter aria-label="Mức âm microphone" min={0} max={1} value={mic ? level : 0} className="w-16"/>
      <Button disabled={!connected || busy} aria-pressed={camera} variant="secondary" onClick={() => toggle(false)}>
        {camera ? <Video/> : <VideoOff/>}{camera ? "Camera đang phát" : "Bật camera"}
      </Button>
      <InputSelect kind="videoinput" label="Camera" onError={failed}/>
    </div>
    {error && <p role="alert" className="mt-1 text-sm text-amber-200">{error}</p>}
  </div>;
}
