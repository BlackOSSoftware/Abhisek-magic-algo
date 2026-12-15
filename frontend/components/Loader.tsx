"use client";

import { useId } from "react";
import styles from "./Loader.module.css";

type LoaderProps = {
  /** Scale factor (1 = 100px) */
  size?: number;
  label?: string;
  className?: string;
  /** Center in a full-width block */
  fullscreen?: boolean;
};

export function Loader({ size = 1, label, className, fullscreen }: LoaderProps) {
  const uid = useId().replace(/:/g, "");
  const maskId = `clipping-${uid}`;

  const body = (
    <div className={[styles.wrap, className].filter(Boolean).join(" ")}>
      <div className={styles.loader} style={{ ["--size" as string]: String(size) }}>
        <svg className={styles.svg} width={100} height={100} viewBox="0 0 100 100" aria-hidden>
          <defs>
            <mask id={maskId} className={styles.clipping}>
              <polygon points="0,0 100,0 100,100 0,100" fill="black" />
              <polygon points="25,25 75,25 50,75" fill="white" />
              <polygon points="50,25 75,75 25,75" fill="white" />
              <polygon points="35,35 65,35 50,65" fill="white" />
              <polygon points="35,35 65,35 50,65" fill="white" />
              <polygon points="35,35 65,35 50,65" fill="white" />
              <polygon points="35,35 65,35 50,65" fill="white" />
            </mask>
          </defs>
        </svg>
        <div
          className={styles.box}
          style={{
            mask: `url(#${maskId})`,
            WebkitMask: `url(#${maskId})`,
          }}
        />
      </div>
      {label ? <div className={styles.label}>{label}</div> : null}
    </div>
  );

  if (fullscreen) {
    return <div className={styles.fullscreen}>{body}</div>;
  }
  return body;
}

export default Loader;
