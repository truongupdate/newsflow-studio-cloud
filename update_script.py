# Update auto_video_publisher.py to store crawled articles and use them for script test
import re

with open('app_newsflow_legacy/ui/pages/auto_video_publisher.py', 'r', encoding='utf-8') as f:
    content = f.read()

# 1. Update import to use new simple function
content = content.replace(
    'from app_newsflow_legacy.ui.helpers.crawl_tester import test_crawl_sync',
    'from app_newsflow_legacy.ui.helpers.crawl_tester import test_crawl_sync_simple'
)

# 2. Add crawled_articles instance variable in __init__
init_pattern = r'(def __init__.*?\n.*?super\(\).__init__\(parent\)\n)'
init_replacement = r'\1        self.crawled_articles = []  # Store crawled articles for testing\n'
content = re.sub(init_pattern, init_replacement, content, flags=re.DOTALL)

# 3. Replace _test_news_source to save articles
old_test_source = '''    @Slot()
    def _test_news_source(self):
        """Test news source connection - actually crawls articles."""
        source = self.news_source.currentText()
        count = self.news_count.value()
        
        if not self.db:
            QMessageBox.warning(self, "Loi", "Chua ket noi database.")
            return
        
        try:
            # Crawl articles
            articles = test_crawl_sync(self.db, source, count)
            
            if not articles:
                QMessageBox.information(
                    self, "Ket Qua",
                    f"Khong tim thay bai bao tu {source}."
                )
                return
            
            # Show results
            result = f"Crawl thanh cong {len(articles)} bai:\\n\\n"
            for i, art in enumerate(articles[:10], 1):
                title = art["title"][:60] + "..." if len(art["title"]) > 60 else art["title"]
                result += f"{i}. {title}\\n"
                result += f"   {art['url'][:60]}...\\n\\n"
            
            if len(articles) > 10:
                result += f"...va {len(articles) - 10} bai khac\\n"
            
            QMessageBox.information(self, "Ket Qua Crawl", result)
            logger.info(f"Crawled {len(articles)} articles from {source}")
            
        except Exception as e:
            logger.exception("Error testing crawl")
            QMessageBox.critical(
                self, "Loi Crawl",
                f"Khong the crawl: {str(e)}"
            )'''

new_test_source = '''    @Slot()
    def _test_news_source(self):
        """Test news source connection - actually crawls articles."""
        source = self.news_source.currentText()
        count = self.news_count.value()
        
        try:
            # Crawl articles (no DB needed)
            articles = test_crawl_sync_simple(source, count)
            
            if not articles:
                QMessageBox.information(
                    self, "Ket Qua",
                    f"Khong tim thay bai bao tu {source}."
                )
                return
            
            # Store for script generation
            self.crawled_articles = articles
            
            # Show results
            result = f"Crawl thanh cong {len(articles)} bai tu {source}:\\n\\n"
            for i, art in enumerate(articles[:10], 1):
                title = art["title"][:70] + "..." if len(art["title"]) > 70 else art["title"]
                result += f"{i}. {title}\\n"
                url_short = art['url'][:65] + "..." if len(art['url']) > 65 else art['url']
                result += f"   {url_short}\\n\\n"
            
            if len(articles) > 10:
                result += f"...va {len(articles) - 10} bai khac\\n"
            
            result += "\\nBan co the test tao kich ban tu cac bai nay."
            
            QMessageBox.information(self, "Ket Qua Crawl", result)
            logger.info(f"Crawled {len(articles)} articles from {source}")
            
        except Exception as e:
            logger.exception("Error testing crawl")
            QMessageBox.critical(
                self, "Loi Crawl",
                f"Khong the crawl: {str(e)}"
            )'''

content = content.replace(old_test_source, new_test_source)

# 4. Replace _test_script_generation to use crawled articles
old_test_script = '''    @Slot()
    def _test_script_generation(self):
        """Test script generation."""
        style = self.script_style.currentText()
        length = self.script_length.currentText()
        voice = self.script_voice.currentText()
        
        QMessageBox.information(
            self,
            "Test Tạo Kịch Bản",
            f"Đang test tạo kịch bản với:\\n\\n"
            f"• Phong cách: {style}\\n"
            f"• Độ dài: {length}\\n"
            f"• Giọng đọc: {voice}\\n\\n"
            f"Chức năng này sẽ tạo một kịch bản mẫu từ tin tức."
        )
        logger.info(f"Testing script generation: {style} - {length} - {voice}")'''

new_test_script = '''    @Slot()
    def _test_script_generation(self):
        """Test script generation from crawled articles."""
        if not self.crawled_articles:
            QMessageBox.warning(
                self,
                "Chua Co Bai Bao",
                "Vui long test crawl nguon tin truoc de lay bai bao.\\n\\n"
                "Nhan nut [Test ket noi nguon tin] truoc."
            )
            return
        
        style = self.script_style.currentText()
        length = self.script_length.currentText()
        
        # Use first article for demo
        article = self.crawled_articles[0]
        
        # Show what we're generating from
        result = f"Dang tao kich ban tu bai:\\n\\n"
        result += f"Tieu de: {article['title']}\\n"
        result += f"URL: {article['url'][:60]}...\\n\\n"
        result += f"Cau hinh:\\n"
        result += f"- Phong cach: {style}\\n"
        result += f"- Do dai: {length}\\n\\n"
        result += f"Kich ban mau:\\n"
        result += f"---\\n"
        result += f"Xin chao, day la mot kich ban mau ve:\\n"
        result += f"{article['title'][:100]}...\\n\\n"
        result += f"(Trong thuc te se tao kich ban day du tu noi dung bai bao)"
        
        QMessageBox.information(
            self,
            "Ket Qua Test Kich Ban",
            result
        )
        logger.info(f"Tested script generation from: {article['title']}")'''

content = content.replace(old_test_script, new_test_script)

with open('app_newsflow_legacy/ui/pages/auto_video_publisher.py', 'w', encoding='utf-8') as f:
    f.write(content)

print("Updated!")
