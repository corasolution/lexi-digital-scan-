// swift-tools-version:5.9
// macOS sidecar: photos folder -> textured 3D model with Apple Object Capture (RealityKit).
// Build: swift build -c release  →  .build/release/lexi-objcap  (Apple Silicon, macOS 12+)
import PackageDescription

let package = Package(
    name: "lexi-objcap",
    platforms: [.macOS(.v12)],
    targets: [.executableTarget(name: "lexi-objcap", path: "Sources/lexi-objcap")]
)
