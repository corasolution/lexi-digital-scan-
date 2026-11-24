// lexi-objcap <images-dir> <output.obj|.usdz> [--detail preview|reduced|medium|full|raw]
// Prints one JSON line per update on stdout: {"progress":0.42} … {"done":true,"output":"…"}
// UNTESTED in the build workspace (Linux) — written against RealityKit's PhotogrammetrySession API.
import Foundation
import RealityKit

func emit(_ obj: [String: Any]) {
    if let d = try? JSONSerialization.data(withJSONObject: obj), let s = String(data: d, encoding: .utf8) {
        print(s); fflush(stdout)
    }
}

let args = CommandLine.arguments
guard args.count >= 3 else {
    FileHandle.standardError.write("usage: lexi-objcap <images-dir> <output.obj|.usdz> [--detail medium]\n".data(using: .utf8)!)
    exit(2)
}
let input = URL(fileURLWithPath: args[1], isDirectory: true)
let output = URL(fileURLWithPath: args[2])
var detail: PhotogrammetrySession.Request.Detail = .medium
if let i = args.firstIndex(of: "--detail"), i + 1 < args.count {
    detail = ["preview": .preview, "reduced": .reduced, "medium": .medium, "full": .full, "raw": .raw][args[i + 1]] ?? .medium
}

guard PhotogrammetrySession.isSupported else {
    emit(["error": "Object Capture is not supported on this Mac (needs Apple Silicon or a supported GPU)"]); exit(3)
}

var config = PhotogrammetrySession.Configuration()
config.featureSensitivity = .high        // archives: plain surfaces need every feature
config.sampleOrdering = .sequential      // orbit capture order

do {
    let session = try PhotogrammetrySession(input: input, configuration: config)
    Task {
        do {
            for try await out in session.outputs {
                switch out {
                case .requestProgress(_, let fraction): emit(["progress": fraction])
                case .requestComplete(_, let result):
                    if case .modelFile(let url) = result { emit(["done": true, "output": url.path]) }
                case .requestError(_, let err): emit(["error": "\(err)"]); exit(1)
                case .processingComplete: exit(0)
                case .invalidSample(let id, let reason): emit(["invalid_sample": id, "reason": reason])
                case .skippedSample(let id): emit(["skipped_sample": id])
                default: break
                }
            }
        } catch { emit(["error": "\(error)"]); exit(1) }
    }
    try session.process(requests: [.modelFile(url: output, detail: detail)])
    RunLoop.main.run()
} catch {
    emit(["error": "\(error)"]); exit(1)
}
