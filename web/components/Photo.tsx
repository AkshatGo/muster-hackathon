const PHOTOS = {
  cart: { sizes: [750, 1500], width: 1500, height: 1240 },
  vendor: { sizes: [500, 1000], width: 1000, height: 1331 },
  fabric: { sizes: [500, 1000], width: 1000, height: 1332 },
};

/** Street and shop photos from Unsplash. Each photographer is credited in the footer. */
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
