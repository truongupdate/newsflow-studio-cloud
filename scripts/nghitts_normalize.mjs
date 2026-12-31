import { stdin, stdout, stderr, exit } from "node:process";
import { processVietnameseText } from "../third_party/nghitts/src/utils/vietnamese-processor.js";

let input = "";

stdin.setEncoding("utf8");
stdin.on("data", (chunk) => {
  input += chunk;
});

stdin.on("end", () => {
  try {
    const capturedLogs = [];
    const originalLog = console.log;
    console.log = (...args) => {
      capturedLogs.push(
        args
          .map((item) => {
            if (typeof item === "string") {
              return item;
            }
            try {
              return JSON.stringify(item);
            } catch {
              return String(item);
            }
          })
          .join(" ")
      );
    };
    const output = processVietnameseText(String(input || ""));
    console.log = originalLog;
    stdout.write(
      JSON.stringify({
        ok: true,
        text: output,
        logs: capturedLogs,
      })
    );
  } catch (error) {
    stderr.write(
      JSON.stringify({
        ok: false,
        error: error instanceof Error ? error.message : String(error),
      })
    );
    exit(1);
  }
});

stdin.resume();
