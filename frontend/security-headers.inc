# Security headers for every console response. Included at server level and in each
# location that sets its own add_header (nginx drops inherited headers there).
add_header X-Content-Type-Options nosniff always;
add_header Referrer-Policy no-referrer always;
add_header X-Frame-Options DENY always;
add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;
# Cross-origin isolation. "credentialless" (not require-corp) so presigned previews
# from the object store still load; they carry no cookies.
add_header Cross-Origin-Opener-Policy same-origin always;
add_header Cross-Origin-Embedder-Policy credentialless always;
add_header Cross-Origin-Resource-Policy same-origin always;
# Only this origin and the object store (presigned uploads, previews, downloads).
add_header Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob: ${MEDIA_ORIGINS}; media-src 'self' blob: ${MEDIA_ORIGINS}; connect-src 'self' ${MEDIA_ORIGINS}; font-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'" always;
