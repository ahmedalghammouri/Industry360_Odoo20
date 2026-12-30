# أودو 20 لإندستري 360 على سيرفر هوستنجر

Odoo 20 Enterprise و PostgreSQL 16 في Docker، خلف Traefik الموجود على السيرفر.

| | الإنتاج `prod` | الاختبار `test` |
|---|---|---|
| الفرع على جيت هاب | `main` | `staging` |
| الفولدر على السيرفر | `/opt/industry360/prod` | `/opt/industry360/test` |
| قاعدة البيانات والملفات | مستقلة | مستقلة، ومفصولة عن البريد والدفع والبنوك |

بيئة تالتة اختيارية `community` في `/opt/industry360/community`: أودو Community من غير ملفات Enterprise، من فرع `main`، بقاعدة
وملفات مستقلة. تتجهز بإضافة الدومين الثالث لأمر `setup.sh`.

الريبو فيه الكود بس. الباسوردات (`.env`) والنسخ الاحتياطية وملفات Enterprise المرخصة على السيرفر فقط.

## الشغل اليومي (زي Odoo.sh)
حط الموديولات في `addons/`. ارفع على `staging`، جرّب، وبعدها ادمج في `main`.
السيرفر بيشوف الجديد كل دقيقة، وبعدها:
1. ياخد نسخة احتياطية.
2. ينزل الكود ويثبت مكتبات `requirements.txt`.
3. يحدّث الموديولات المتثبتة اللي ملفاتها اتغيرت. الموديول الجديد بيتثبت من شاشة التطبيقات.
4. لو التحديث فشل، يرجع الكود والبيانات زي ما كانوا، ويستنى commit جديد.

## الأوامر على السيرفر
```bash
i360 prod status              # الحالة والنسخ الاحتياطية
i360 prod logs                # السجل
i360 prod shell               # Odoo shell
i360 prod psql                # SQL
i360 prod backup              # نسخة احتياطية الآن
i360 prod restore FILE.zip    # استرجاع نسخة (من هنا أو من Odoo.sh مع filestore)
i360 prod update sale,account # تحديث موديولات يدويا
i360 test empty               # اختبار جديد فاضي بنفس تطبيقات الإنتاج (كلمة مرور admin في /opt/industry360/test/.env)
i360 test refresh             # بيانات الاختبار = نسخة من الإنتاج
```
كل الأوامر تشتغل مع `test` أو `community` بدل `prod`. سجل النشر: `journalctl -u i360-deploy@prod`

النسخ الاحتياطية كل يوم في `/opt/industry360/backups`: آخر 7 أيام و4 أسابيع و3 شهور.
**النسخ دي على نفس السيرفر، فلازم تتنسخ لمكان تاني كمان.**

## وضع hold و live
الإنتاج بيبدأ على `hold`: النظام شغال، لكن المهام المجدولة والبريد الصادر واقفين، عشان مايتكررش الشغل مع Odoo.sh.
يوم التحويل: وقّف الشغل على Odoo.sh، خد منه آخر نسخة، استرجعها، وبعدها:
```bash
i360 prod live
```

## التجهيز أول مرة
1. سجلين DNS من نوع A على IP السيرفر.
2. نزّل الريبو وشغّل:
   ```bash
   bash deploy/setup.sh PROD_DOMAIN TEST_DOMAIN [COMMUNITY_DOMAIN]
   ```
3. انسخ Odoo Enterprise 20 إلى `/opt/industry360/enterprise`. لازم تاريخه يكون زي تاريخ قاعدة البيانات أو أحدث،
   وتاريخ الصورة في `deploy/Dockerfile` قريب منه.
4. `i360 prod restore FILE.zip` ثم `i360 test empty`

لو الريبو Private، السيرفر محتاج Deploy key للقراءة فقط، و`I360_REPO` بعنوان SSH عند تشغيل `setup.sh`.
بعد أي تعديل في `deploy/i360.sh` أو `deploy/systemd` شغّل `setup.sh` مرة تانية.
