# Get a RapidAPI key for TikTok Stream Key Generator

Use this guide to subscribe to the **TikTok LIVE Studio API Signer**, copy your RapidAPI key, and save it in the app. The key is required for the app's LIVE Studio/Android signing workflow.

Screenshots were captured on **22 November 2026**. Red rectangles mark the controls to use. Account images and API keys are hidden; app screenshots use temporary demo settings. RapidAPI may change its layout, prices, or limits, so check the details shown on your own screen.

If you lose your place, use these direct links:

| Where you need to go | Direct link |
| --- | --- |
| Create an account (steps 1–2) | [RapidAPI signup](https://rapidapi.com/auth/sign-up) |
| Sign in to an existing account | [RapidAPI sign-in](https://rapidapi.com/auth/login) |
| Find the signer (step 3) | [API overview](https://rapidapi.com/Loukious/api/tiktok-live-studio-api-signer1) |
| Choose or reopen a subscription (steps 4–5) | [Subscription plans](https://rapidapi.com/Loukious/api/tiktok-live-studio-api-signer1/pricing) |
| Run the sample and find your key (steps 6–7) | [Generate Frame Signature in Batch playground](https://rapidapi.com/Loukious/api/tiktok-live-studio-api-signer1/playground/Generate%20Frame%20Signature%20in%20Batch) |
| Get the app (steps 8–10) | [Latest app release](https://github.com/Loukious/TikTokStreamKeyGenerator/releases/latest) |

## 1. Open the signer page and sign up

Open [TikTok LIVE Studio API Signer on RapidAPI](https://rapidapi.com/Loukious/api/tiktok-live-studio-api-signer1). Check that the API name is **Tiktok Live Studio API Signer** and the provider is **Loukious**. Click **Sign Up** in the top-right corner.

Already have a RapidAPI account? Click **Sign In**, log in, and continue with step 3.

![Signer page with Sign Up highlighted](screenshots/rapidapi/01-open-api-sign-up.png)

## 2. Create your RapidAPI account

On the [signup page](https://rapidapi.com/auth/sign-up), choose **Signup with Google** or **Signup with Github**, or fill in **Username**, **Email**, **Password**, and **Confirm password**. For email signup, review the terms and privacy policy, select the agreement checkbox, and click **Next**. Complete any remaining account setup and email verification RapidAPI asks for, then sign in.

![Signup page with Google signup, the account form, and Next highlighted](screenshots/rapidapi/02-create-account.png)

## 3. Open the subscription plans

Return to the [signer page](https://rapidapi.com/Loukious/api/tiktok-live-studio-api-signer1) while signed in. Click **Subscribe to run** near the top-right of the API content. You can also open the plans by clicking a card under **Subscription plans**.

Having a RapidAPI account and a key does not automatically subscribe you to this API.

![Signed-in signer page with Subscribe to run highlighted](screenshots/rapidapi/03-open-subscription-plans.png)

## 4. Choose a plan

On the [pricing page](https://rapidapi.com/Loukious/api/tiktok-live-studio-api-signer1/pricing), review the request allowance, rate limit, and any platform fees. To start with **Basic**, click **Start Free Plan**. Choose a paid plan if its allowance better suits your usage.

At capture time, Basic was listed at **$0/month**, with **7,000 requests/day** and a **250 requests/minute** rate limit. The page also listed a bandwidth allowance and charges above it. Use the current pricing page as the source for your plan's terms.

![Pricing page with Basic's Start Free Plan button highlighted](screenshots/rapidapi/04-choose-plan.png)

## 5. Confirm the subscription

Check the API name, selected plan, allowance, and **Total due today**. Click **Subscribe** to finish. After a successful subscription, RapidAPI takes you directly to the **playground**. Continue there with step 6.

The Basic checkout shown here says **Free Plan Subscription** and does not require a payment method. If you choose a paid plan or RapidAPI shows a different checkout, complete the billing details it requests after reviewing the total.

Lost the checkout? Reopen [Subscription plans](https://rapidapi.com/Loukious/api/tiktok-live-studio-api-signer1/pricing) and select your plan again. If you already subscribed, open the [playground](https://rapidapi.com/Loukious/api/tiktok-live-studio-api-signer1/playground/Generate%20Frame%20Signature%20in%20Batch) instead.

![Basic checkout with the Subscribe button highlighted](screenshots/rapidapi/05-confirm-subscription.png)

## 6. Continue in the playground

After subscribing, you should already be in the playground. Select **Generate Frame Signature in Batch** in the left sidebar if a different endpoint is open. Keep the intended RapidAPI application selected in the **Application** dropdown; the default application is enough for a personal setup.

Lost this page? [Open the Generate Frame Signature in Batch playground directly](https://rapidapi.com/Loukious/api/tiktok-live-studio-api-signer1/playground/Generate%20Frame%20Signature%20in%20Batch). You can also use **Open playground** on the [API overview](https://rapidapi.com/Loukious/api/tiktok-live-studio-api-signer1).

The top-right button should say **Run**. If it says **Subscribe to run**, sign in to the account you subscribed with and check that step 5 completed.

![Subscribed playground with the endpoint and Application dropdown highlighted](screenshots/rapidapi/06-open-playground.png)

## 7. Run the sample, open Code snippet, and copy your key

Use the [Generate Frame Signature in Batch playground](https://rapidapi.com/Loukious/api/tiktok-live-studio-api-signer1/playground/Generate%20Frame%20Signature%20in%20Batch) for all three actions below.

### 7a. Click Run first

Leave the supplied **PC (Windows)** sample body selected and click **Run** in the top-right corner. Wait for the request to finish. This sends a sample API request and opens the request/response panel at the bottom of the page.

![Subscribed playground with Run highlighted before the request](screenshots/rapidapi/07a-run-request.png)

### 7b. Open the Code snippet tab

In the panel that appeared after **Run**, click **Code snippet**, next to **Request** and **Response**. The screenshot below shows the panel after a successful **200 OK** response.

![Response panel after Run with the Code snippet tab highlighted](screenshots/rapidapi/07b-open-code-snippet.png)

### 7c. Select and copy only the key value

With **Target: Shell** and **Client: cURL**, find the line containing **x-rapidapi-key**. Select only the long key value after `x-rapidapi-key:` and copy it with **Ctrl+C** on Windows/Linux or **Command+C** on macOS. Leave out the header name, quotes, spaces, and the rest of the snippet. The red rectangle below marks the value to select.

The screenshot hides the key. Copy the actual value from your own RapidAPI account. **X-RapidAPI-Host** is the API's hostname, not the key. The **Copy snippet** button copies the entire request, which cannot be pasted directly into the app's key field.

![Code snippet after Run with only the API key value highlighted; the key is hidden](screenshots/rapidapi/07-copy-api-key.png)

## 8. Open the app's settings

Open **TikTok Stream Key Generator** and click **Settings** in the top toolbar. You can also press **Ctrl+,**.

![App toolbar with Settings highlighted](screenshots/rapidapi/08-open-app-settings.png)

## 9. Paste the key into Account settings

Select the **Account** tab. Click the **RapidAPI Key** field and paste the key you copied. The app masks the value as you type. Use your RapidAPI key here, not your TikTok password or OBS stream key.

![Account settings with the Account tab and RapidAPI Key field highlighted](screenshots/rapidapi/09-paste-api-key.png)

## 10. Save the key

Click **Done**. Closing the Settings window saves the key. You can now continue with TikTok login and your normal stream setup.

![Account settings with Done highlighted and a masked demo key in the field](screenshots/rapidapi/10-save-api-key.png)

## If the app reports a key or subscription error

- Confirm that the key came from the same RapidAPI account/application that has access to **TikTok LIVE Studio API Signer**.
- Check that step 5 completed and the subscription is active. Opening the pricing page alone does not subscribe you.
- Copy the key again without the header name, quotes, or extra spaces, then click **Done** in app settings.
- If the request allowance or rate limit is exhausted, wait for its reset or choose a suitable plan. The app displays **RapidAPI Quota** in Account settings after usage information is available.

Keep your key private. Do not post it in the wiki, issues, screenshots, or chat messages. The signer subscription does not grant TikTok LIVE eligibility; your TikTok account still needs the required access.
