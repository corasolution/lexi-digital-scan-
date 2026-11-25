// lexi-objcap <images-dir> <output.obj|.usdz> [--detail preview|reduced|medium|full|raw]
// Prints one JSON line per update on stdout: {"progress":0.42} … {"done":true,"output":"…"}
// Tested on an Apple M5, macOS 27 (25 Nov 2026): 36-photo orbit → textured model in ~20 s.
// RealityKit writes a model only to a .usdz FILE or a DIRECTORY (OBJ + MTL + textures): for an .obj
// output the model is built in a temporary folder, its files are moved next to the requested path and
// the .obj is renamed to it (the .mtl / texture names inside stay valid).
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
let wantsObj = output.pathExtension.lowercased() == "obj"
let target = wantsObj
    ? output.deletingLastPathComponent().appendingPathComponent(".objcap-\(ProcessInfo.processInfo.processIdentifier)", isDirectory: true)
    : output
if wantsObj { try? FileManager.default.createDirectory(at: target, withIntermediateDirectories: true) }

/// OBJ: move the folder's files next to `output`, the .obj renamed to `output`; returns the final path.
func finishObj() throws -> String {
    let fm = FileManager.default
    let dir = output.deletingLastPathComponent()
    var obj: URL? = nil
    for f in try fm.contentsOfDirectory(at: target, includingPropertiesForKeys: nil) {
        let dest = f.pathExtension.lowercased() == "obj" ? output : dir.appendingPathComponent(f.lastPathComponent)
        try? fm.removeItem(at: dest)
        try fm.moveItem(at: f, to: dest)
        if f.pathExtension.lowercased() == "obj" { obj = dest }
    }
    try? fm.removeItem(at: target)
    guard let o = obj else { throw NSError(domain: "lexi-objcap", code: 4, userInfo: [NSLocalizedDescriptionKey: "no OBJ was written"]) }
    return o.path
}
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
                    if case .modelFile(let url) = result {
                        emit(["done": true, "output": wantsObj ? try finishObj() : url.path])
                    }
                case .requestError(_, let err): emit(["error": "\(err)"]); exit(1)
                case .processingComplete: exit(0)
                case .invalidSample(let id, let reason): emit(["invalid_sample": id, "reason": reason])
                case .skippedSample(let id): emit(["skipped_sample": id])
                default: break
                }
            }
        } catch { emit(["error": "\(error)"]); exit(1) }
    }
    try session.process(requests: [.modelFile(url: target, detail: detail)])
    RunLoop.main.run()
} catch {
    emit(["error": "\(error)"]); exit(1)
}
