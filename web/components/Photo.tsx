const PHOTOS = {
  signing: { sizes: [800, 1600], width: 1600, height: 1129 },
  desk: { sizes: [600, 1200], width: 1200, height: 1152 },
  returns: { sizes: [500, 1000], width: 1000, height: 1200 },
};

/** Photos by EqualStock on Unsplash, credited in the footer. */
export function Photo({
  name,
  alt,
  sizes,
  first = false,
}: {
  name: keyof typeof PHOTOS;
  alt: string;
  sizes: string;
  first?: boolean;
}) {
  const photo = PHOTOS[name];
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      className={`photo photo-${name}`}
      src={`/photos/${name}-${photo.sizes[0]}.webp`}
      srcSet={photo.sizes.map((size) => `/photos/${name}-${size}.webp ${size}w`).join(", ")}
      sizes={sizes}
      width={photo.width}
      height={photo.height}
      alt={alt}
      loading={first ? "eager" : "lazy"}
      fetchPriority={first ? "high" : undefined}
    />
  );
}
