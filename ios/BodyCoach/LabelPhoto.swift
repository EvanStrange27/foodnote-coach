import Foundation
import ImageIO
import UniformTypeIdentifiers

enum LabelPhoto {
    // Model coordinates use a top-left origin in the upright image.
    static func crop(_ data: Data, box: [Double]?, margin: Double = 0.15) throws -> Data? {
        guard let b = box, b.count == 4, b.allSatisfy(\.isFinite), b[2] > 0.01, b[3] > 0.01,
              let src = CGImageSourceCreateWithData(data as CFData, nil),
              let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString: Any],
              let w = props[kCGImagePropertyPixelWidth] as? Int, let h = props[kCGImagePropertyPixelHeight] as? Int else { return nil }
        let unit = CGRect(x: 0, y: 0, width: 1, height: 1)
        let region = CGRect(x: b[0], y: b[1], width: b[2], height: b[3])
            .insetBy(dx: -b[2] * margin, dy: -b[3] * margin / 3).intersection(unit)
        guard !region.isNull, region.width > 0.01, region.height > 0.01,
              let image = CGImageSourceCreateThumbnailAtIndex(src, 0, [
                kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: max(w,h)] as CFDictionary) else { return nil }
        let width = CGFloat(image.width), height = CGFloat(image.height)
        let pixel = CGRect(x: region.minX * width, y: region.minY * height, width: region.width * width, height: region.height * height)
        guard var patch = image.cropping(to: pixel.integral) else { return nil }
        let scale = 3200.0 / Double(max(patch.width, patch.height))
        if scale < 1 {
            let w = max(1,Int(Double(patch.width)*scale)), h = max(1,Int(Double(patch.height)*scale))
            guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
            ctx.interpolationQuality = .high
            ctx.draw(patch, in: CGRect(x: 0,y: 0,width: w,height: h))
            guard let resized = ctx.makeImage() else { return nil }
            patch = resized
        }
        let bytes = NSMutableData()
        guard let dst = CGImageDestinationCreateWithData(bytes, UTType.jpeg.identifier as CFString, 1, nil) else { throw AppIssue("无法保存标签裁图。") }
        CGImageDestinationAddImage(dst, patch, [kCGImageDestinationLossyCompressionQuality: 0.83] as CFDictionary)
        guard CGImageDestinationFinalize(dst) else { throw AppIssue("无法保存标签图片。") }
        return bytes as Data
    }
}
