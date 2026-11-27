import asyncio
from playwright.async_api import async_playwright

async def check_content():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.goto('http://localhost:8501', wait_until='networkidle', timeout=60000)
        await page.wait_for_timeout(10000)
        await page.screenshot(path='screenshot_check.png', full_page=True)
        content = await page.content()
        print('Content length:', len(content))
        for keyword in ['Recommended', 'AVOID', 'SHIFT_IN', 'Avoid', 'Shift In', '21:00', 'August', 'stDataFrame', 'Negative', 'Load-Shift', 'Expected', 'Saving']:
            idx = content.find(keyword)
            if idx >= 0:
                print(f'  Found "{keyword}" at {idx}: ...{content[max(0,idx-50):idx+100]}...')
        await browser.close()

asyncio.run(check_content())