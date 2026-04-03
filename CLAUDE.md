pjaudioreview is a Python based tool that opens an H264 or H265 file (in .mp4 format), and reviews audio characteristics.  It prints:

* the lowest audio level (in dbFS)
* the average audio level (in dBFS)
* the peak audio level (in dbFS)

It also notes when the dBFS exceeds -0 -- i.e. when distortion/overdriving occurs.
