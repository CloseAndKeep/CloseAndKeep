/**
 * People log in with Google or an emailed link. The password forms are hidden, not removed:
 * set NEXT_PUBLIC_PASSWORD_SIGN_IN=true to show them in place of the email link.
 */
export const passwordSignInEnabled = process.env.NEXT_PUBLIC_PASSWORD_SIGN_IN === "true";
